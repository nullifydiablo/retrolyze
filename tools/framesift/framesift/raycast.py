"""Test points from recorded frames against a fixed, local collision mesh."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Protocol, TextIO

import numpy as np


DEFAULT_EPSILON = 0.001  # World units excluded at each end of a segment.


def _numbers(value, label: str) -> np.ndarray:
    try:
        data = np.asarray(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a rectangular array of numbers") from exc
    if data.dtype.kind not in "fiu" or not np.isfinite(data).all():
        raise ValueError(f"{label} must contain finite numbers")
    return data.astype(np.float64, copy=False)


class Scene(Protocol):
    def is_visible_many(self, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
        """Return one boolean per pair of (N, 3) endpoints."""
        ...


class TriangleScene:
    """Two-sided, double-precision reference for small triangle sets."""

    def __init__(self, triangles):
        mesh = _numbers(triangles, "triangles")
        if mesh.shape == (0,):
            mesh = mesh.reshape(0, 3, 3)
        if mesh.ndim != 3 or mesh.shape[1:] != (3, 3):
            raise ValueError("triangles must have shape (N, 3, 3)")
        self.a = mesh[:, 0].copy()
        self.ab = mesh[:, 1] - self.a
        self.ac = mesh[:, 2] - self.a
        self.scale = np.linalg.norm(self.ab, axis=1) * np.linalg.norm(self.ac, axis=1)

    def is_visible_many(self, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
        # Möller–Trumbore. Vectorize over triangles, keeping memory independent
        # of the number of sampled points. Direction spans one whole segment.
        clear = np.ones(len(starts), dtype=bool)
        for index, (start, end) in enumerate(zip(starts, ends, strict=True)):
            direction = end - start
            p = np.cross(direction, self.ac)
            det = np.einsum("ij,ij->i", self.ab, p)
            # Exclude parallel, coplanar and degenerate intersections.
            valid = np.abs(det) > 1e-12 * self.scale * np.linalg.norm(direction)
            if not valid.any():
                continue
            offset = start - self.a[valid]
            q = np.cross(offset, self.ab[valid])
            inv = 1.0 / det[valid]
            u = np.einsum("ij,ij->i", offset, p[valid]) * inv
            v = (q @ direction) * inv
            t = np.einsum("ij,ij->i", self.ac[valid], q) * inv
            # Include shared edges so a seam between triangles cannot leak.
            inside = (u >= -1e-10) & (v >= -1e-10) & (u + v <= 1 + 1e-10)
            clear[index] = not np.any(inside & (t > 0) & (t < 1))
        return clear


def _cached_mesh(name: str, version: int | None) -> Path:
    # Passing a bare name to Awpy can download a missing release. Resolve the
    # file locally so this tool can process a recording entirely offline.
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("use a map name such as de_nuke or pass a local .mesh path")
    root = Path(os.environ.get("AWPY_DATA_DIR") or Path.home() / ".awpy").expanduser()
    if version is None:
        versions = sorted((int(p.name) for p in root.glob("*") if p.name.isdecimal()), reverse=True)
    else:
        versions = [version]
    for release in versions:
        candidate = root / str(release) / "geometry" / f"{name}.mesh"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no cached {name} mesh for the requested release in {root}. "
                            "Supply --mesh or cache the matching release with awpy get")


class AwpyScene:
    """Load an Awpy 3.x collision mesh once per recording."""

    def __init__(self, source: str | Path, *, version: int | None = None):
        if isinstance(source, Path) or source.lower().endswith(".mesh"):
            if version is not None:
                raise ValueError("version applies only to a cached map name")
            self.path = Path(source)
            if not self.path.is_file():
                raise FileNotFoundError(f"missing mesh {self.path}")
        else:
            self.path = _cached_mesh(source, version)
        try:
            from awpy import VisibilityChecker
        except ImportError as exc:
            raise RuntimeError("the map backend requires awpy>=3.3,<4") from exc
        self.checker = VisibilityChecker(self.path)

    def is_visible_many(self, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
        if hasattr(self.checker, "is_visible_many"):
            return np.asarray(self.checker.is_visible_many(starts, ends))
        # Support builds that expose only the single-segment interface.
        return np.array([self.checker.is_visible(tuple(a), tuple(b))
                         for a, b in zip(starts, ends, strict=True)], dtype=bool)


def _in_view(points: np.ndarray, matrix) -> np.ndarray:
    projection = _numbers(matrix, "clip_from_world")
    if projection.shape != (4, 4):
        raise ValueError("clip_from_world must be 4 by 4")
    x, y, z, w = (points @ projection[:, :3].T + projection[:, 3]).T
    return (w > 0) & (np.abs(x) <= w) & (np.abs(y) <= w) & (z >= 0) & (z <= w)


def analyze_frame(frame: dict, scene: Scene, *, endpoint_epsilon: float = DEFAULT_EPSILON) -> dict:
    """Return per-sample and group visibility, preserving input point order."""
    if not math.isfinite(endpoint_epsilon) or endpoint_epsilon < 0:
        raise ValueError("endpoint_epsilon must be finite and nonnegative")
    if not isinstance(frame, dict) or not isinstance(frame.get("groups"), dict):
        raise ValueError("each frame needs a groups object")
    eye = _numbers(frame.get("eye"), "eye")
    if eye.shape != (3,):
        raise ValueError("eye must be a single xyz point")

    spans = {}
    clouds = []
    count = 0
    for name, raw in frame["groups"].items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("group names must be nonempty strings")
        cloud = _numbers(raw, f"group {name!r}")
        if cloud.shape == (0,):
            cloud = cloud.reshape(0, 3)
        if cloud.ndim != 2 or cloud.shape[1] != 3:
            raise ValueError(f"group {name!r} must contain an array of xyz points")
        clouds.append(cloud)
        spans[name] = slice(count, count + len(cloud))
        count += len(cloud)
    points = np.concatenate(clouds) if clouds else np.empty((0, 3))
    matrix = frame.get("clip_from_world")
    in_view = None if matrix is None else _in_view(points, matrix)

    # Shorten by a fixed distance, not a fraction of the ray length. A segment
    # shorter than the two margins has no interior surface to test.
    vectors = points - eye
    lengths = np.linalg.norm(vectors, axis=1)
    active = lengths > 2 * endpoint_epsilon
    clear = np.ones(count, dtype=bool)
    if active.any():
        shift = vectors[active] * (endpoint_epsilon / lengths[active, None])
        hits = np.asarray(scene.is_visible_many(eye + shift, points[active] - shift))
        if hits.shape != (int(active.sum()),) or hits.dtype.kind != "b":
            raise ValueError("scene must return one boolean per tested segment")
        clear[active] = hits

    visible = clear if in_view is None else clear & in_view
    result = {"groups": {}, "any_visible": bool(visible.any()), "fov_applied": in_view is not None}
    if "frame_id" in frame:
        result["frame_id"] = frame["frame_id"]
    for name, span in spans.items():
        result["groups"][name] = {
            "clear": clear[span].tolist(),
            "in_view": None if in_view is None else in_view[span].tolist(),
            "visible": visible[span].tolist(),
            "any_visible": bool(visible[span].any()),
            "visible_count": int(visible[span].sum()),
            "point_count": span.stop - span.start,
        }
    return result


def process_stream(source: TextIO, target: TextIO, scene: Scene, *,
                   endpoint_epsilon: float = DEFAULT_EPSILON) -> None:
    """Read and write one JSON object per nonblank line."""
    for number, line in enumerate(source, 1):
        if not line.strip():
            continue
        try:
            result = analyze_frame(json.loads(line), scene, endpoint_epsilon=endpoint_epsilon)
            target.write(json.dumps(result, allow_nan=False, separators=(",", ":")) + "\n")
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"frame input line {number}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mesh = parser.add_mutually_exclusive_group(required=True)
    mesh.add_argument("--triangles", type=Path, help="JSON array of small reference triangles")
    mesh.add_argument("--mesh", type=Path, help="local Awpy .mesh file")
    mesh.add_argument("--map", help="map name in the local Awpy cache")
    parser.add_argument("--version", type=int, help="cached ClientVersion for --map")
    parser.add_argument("--input", type=Path, help="frames JSONL (default stdin)")
    parser.add_argument("--output", type=Path, help="new results JSONL (default stdout)")
    parser.add_argument("--endpoint-epsilon", type=float, default=DEFAULT_EPSILON,
                        help="world units to omit at each endpoint (default 0.001)")
    args = parser.parse_args(argv)
    if args.version is not None and not args.map:
        parser.error("--version requires --map")
    try:
        if args.triangles:
            scene = TriangleScene(json.loads(args.triangles.read_text(encoding="utf-8-sig")))
        else:
            scene = AwpyScene(args.mesh or args.map, version=args.version)
        with ExitStack() as files:
            source, target = sys.stdin, sys.stdout
            if args.input:
                source = files.enter_context(args.input.open(encoding="utf-8-sig"))
            if args.output:
                target = files.enter_context(args.output.open("x", encoding="utf-8"))
            process_stream(source, target, scene, endpoint_epsilon=args.endpoint_epsilon)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
