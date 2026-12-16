"""Read lossless labelled images or a capture stream and write an indexed dataset."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
import json
from pathlib import Path

import numpy as np
from PIL import Image

from .core import Frame, Target, context_crop, extract
from .raycast import Scene, analyze_frame


def _image(root, filename, rgb=False):
    path = (root / filename).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Input paths must stay within the manifest directory")
    with Image.open(path) as im:
        if rgb:
            return np.array(im.convert("RGB"))
        if im.format != "PNG" or im.mode not in ("L", "I;16", "I", "P"):
            raise ValueError(f"{path} must be a single-channel integer PNG")
        return np.array(im)


def _read_frame(row, root):
    labels = _image(root, row["labels"])
    heads = _image(root, row["heads"]) if row.get("heads") else None
    rgb = _image(root, row["rgb"], rgb=True)
    if labels.shape != rgb.shape[:2] or (heads is not None and heads.shape != labels.shape):
        raise ValueError("Frame, label and head dimensions must agree")
    pov = str(row["pov"])
    if not row.get("team") or not pov:
        raise ValueError("POV and team are required")
    targets, seen_labels, players = [], set(), set()
    for instance in row["players"]:
        label, player = instance["label"], str(instance["player"])
        if type(label) is not int or label < 1 or label in seen_labels or player in players:
            raise ValueError("Each player needs a distinct positive label and unique ID")
        if not player or not instance.get("team"):
            raise ValueError("Player and team are required")
        seen_labels.add(label)
        players.add(player)
        if player == pov or instance["team"] == row["team"]:
            continue
        targets.append(Target(player, labels == label, None if heads is None else heads == label,
                              instance.get("groups")))
    return Frame(row["frame_id"], pov, str(row["sequence"]), rgb, targets, row.get("tick"),
                 row.get("eye"), row.get("clip_from_world"))


def manifest_frames(path: Path):
    root = path.resolve().parent
    with path.open(encoding="utf-8-sig") as stream:
        for n, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                frame = _read_frame(json.loads(line), root)
            except (KeyError, ValueError, TypeError, OSError) as exc:
                raise ValueError(f"{path} line {n}: {exc}") from exc
            yield frame


def _trace(frame, target, scene):
    if frame.eye is None or not target.groups:
        raise ValueError(f"Rays requested without eye or sample points at frame {frame.frame_id}, "
                         f"player {target.player}")
    return analyze_frame({"eye": frame.eye, "groups": target.groups,
                          "clip_from_world": frame.clip_from_world}, scene)


def export(frames: Iterable[Frame], out: Path, scene: Scene | None = None, *, rng=None):
    """Stream records. summary.json is written only on clean completion."""
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(f"Use a new or empty output directory, {out} is not empty")
    counts = Counter(frames=0, crops=0, below_minimum=0)
    skipped, heads = Counter(), Counter()
    last = {}
    with (out / "annotations.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for frame in frames:
            key = (str(frame.sequence), str(frame.pov))
            if not isinstance(frame.frame_id, (int, np.integer)) or frame.frame_id <= last.get(key, -1):
                raise ValueError(f"Invalid or non-increasing frame ID {frame.frame_id} for {key}")
            last[key] = frame.frame_id
            counts["frames"] += 1
            if frame.skip_reason:
                skipped[frame.skip_reason] += 1
            seen = set()
            for target in frame.targets:
                if str(target.player) == str(frame.pov) or str(target.player) in seen:
                    raise ValueError(f"Self or duplicate target {target.player} in {key}")
                seen.add(str(target.player))
                result = extract(frame, target, rng=rng)
                if result is None:
                    counts["below_minimum"] += 1
                    continue
                rgba, record = result
                if scene is not None:
                    # A visible sleeve can have every sampled joint behind cover.
                    # Rays never override the denser per-pixel visibility test.
                    record["rays"] = _trace(frame, target, scene)
                    if frame.demo_tick is not None:
                        record["rays"]["points_xyz"] = target.groups
                num = counts["crops"]
                name = f"{num // 1000:06d}/{num:09d}.png"
                record["image"] = "images/" + name
                record["cutout"] = "cutouts/" + name
                line = json.dumps(record, separators=(",", ":"), allow_nan=False)
                rgb = context_crop(frame.rgb, record["window_xywh"])
                for field, pixels in (("image", rgb), ("cutout", rgba)):
                    path = out / record[field]
                    if num % 1000 == 0:
                        path.parent.mkdir(parents=True)
                    with path.open("xb") as file:
                        Image.fromarray(pixels).save(file, format="PNG", compress_level=2)
                stream.write(line + "\n")
                counts["crops"] += 1
                heads[record["head"]["state"]] += 1
    if not counts["frames"]:
        raise ValueError("No frames found. Check the recording and input path")
    stats = {**counts, "views": len(last), "head_states": dict(heads),
             "frame_flags": dict(skipped), "raycasts": scene is not None}
    (out / "summary.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    return stats
