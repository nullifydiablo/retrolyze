"""Per-frame visible-only extraction. No renderer or game dependency."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import random

import numpy as np

SIZE = 128
MIN_PIXELS = 10


@dataclass(slots=True)
class Target:
    player: str
    visible: np.ndarray
    head: np.ndarray | None = None
    groups: dict | None = None


@dataclass(slots=True)
class Frame:
    frame_id: int
    pov: str
    sequence: str
    rgb: np.ndarray
    targets: list[Target]
    tick: float | None = None
    eye: list[float] | None = None
    clip_from_world: list[list[float]] | None = None
    skip_reason: str | None = None
    depth_checked: bool = False
    demo_tick: int | None = None
    server_tick: int | None = None


def _check_mask(mask, shape):
    if mask.dtype != np.bool_ or mask.shape != shape:
        raise ValueError(f"Expected a boolean mask of shape {shape}, got {mask.shape} {mask.dtype}")


def _bounds(xs, ys):
    if not len(xs):
        return None
    x, y = int(xs.min()), int(ys.min())
    w, h = int(xs.max()) - x + 1, int(ys.max()) - y + 1
    return {"xywh": [x, y, w, h], "center": [x + w / 2, y + h / 2]}


@lru_cache(maxsize=32)
def _bins(side):
    # Map each pixel centre to one destination pixel. A single isolated visible
    # texel must survive even if a large subject has to be reduced to fit.
    indices = ((np.arange(side) * 2 + 1) * SIZE) // (2 * side)
    weights = np.bincount(indices, minlength=SIZE)
    return indices, np.outer(weights, weights).reshape(-1)


def _paint(colors, xs, ys, side):
    out = np.zeros((SIZE, SIZE, 4), np.uint8)
    if side == SIZE:
        out[ys, xs, :3] = colors
        out[ys, xs, 3] = 255
        return out, xs, ys

    # Average only foreground colours. The occupancy of each bin supplies
    # alpha. Neither occluding walls nor teammates can bleed into the crop.
    bins, areas = _bins(side)
    u, v = bins[xs], bins[ys]
    labels = v * SIZE + u
    count = np.bincount(labels, minlength=SIZE * SIZE)
    idx = np.flatnonzero(count)
    flat = out.reshape(-1, 4)
    for channel in range(3):
        sums = np.bincount(labels, weights=colors[:, channel], minlength=SIZE * SIZE)
        flat[idx, channel] = np.rint(sums[idx] / count[idx]).astype(np.uint8)
    flat[idx, 3] = np.maximum(1, np.rint(255 * count[idx] / areas[idx])).astype(np.uint8)
    return out, u, v


def _origin(start, stop, extent, side, rng):
    """Uniform legal window starts. Use the whole source axis if it is too short."""
    # The crop contains [start, stop) iff its origin lies in [stop-side, start].
    # Intersect this with the range that retains as much real scenery as possible.
    low = max(stop - side, min(0, extent - side))
    high = min(start, max(0, extent - side))
    return rng.randint(low, high)


def context_crop(rgb, window_xywh):
    """Sample the recorded scene using the exact window and bins of the cutout."""
    left, top, side, _ = window_xywh
    height, width = rgb.shape[:2]
    x, y = max(0, left), max(0, top)
    region = rgb[y:top + side, x:left + side]
    if side > width or side > height:
        # A square cannot fit this frame. Only unrecorded pixels get grey padding.
        padded = np.full((side, side, 3), 114, dtype=np.uint8)
        dx, dy = x - left, y - top
        padded[dy:dy + region.shape[0], dx:dx + region.shape[1]] = region
        region = padded
    if side == SIZE:
        return region

    # Box-average all colours, including real occluders. Share the exact source
    # pixel partition with _paint even at non-integer reduction ratios.
    bins, areas = _bins(side)
    starts = np.searchsorted(bins, np.arange(SIZE))
    sums = np.add.reduceat(region, starts, axis=0, dtype=np.uint64)
    sums = np.add.reduceat(sums, starts, axis=1)
    return np.rint(sums / areas.reshape(SIZE, SIZE, 1)).astype(np.uint8)


def extract(frame: Frame, target: Target, *, rng=None):
    """Return an RGBA array and JSON-safe record, or None below 10 visible pixels."""
    rgb, mask = frame.rgb, target.visible
    if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
        raise ValueError("Expected an H x W x 3 uint8 RGB frame")
    _check_mask(mask, rgb.shape[:2])
    if target.head is not None:
        _check_mask(target.head, mask.shape)
    area = int(np.count_nonzero(mask))
    if area < MIN_PIXELS:
        return None

    # A single instance ID groups even disconnected arms and legs. Work only
    # inside its extent when gathering per-pixel indices on large frames.
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    x0, x1 = int(cols[0]), int(cols[-1]) + 1
    ys, xs = np.nonzero(mask[y0:y1, x0:x1])
    ys += y0
    xs += x0
    side = max(SIZE, x1 - x0, y1 - y0)
    rng = random if rng is None else rng
    left = _origin(x0, x1, rgb.shape[1], side, rng)
    top = _origin(y0, y1, rgb.shape[0], side, rng)
    rgba, u, v = _paint(rgb[ys, xs], xs - left, ys - top, side)
    head = {"state": "unknown", "pixels": None, "source": None, "crop": None}
    if target.head is not None:
        # Always intersect with actual visible pixels, even if the supplied
        # head mask contains an occluded projection of the model.
        selected = target.head[ys, xs]
        count = int(selected.sum())
        head = {
            "state": "visible" if count else "hidden",
            "pixels": count,
            "source": _bounds(xs[selected], ys[selected]),
            "crop": _bounds(u[selected], v[selected]),
        }
    record = {
        "sequence": frame.sequence, "pov": frame.pov, "frame_id": int(frame.frame_id),
        "tick": frame.tick, "player": target.player,
        "frame_wh": [rgb.shape[1], rgb.shape[0]], "window_xywh": [left, top, side, side],
        "scale": SIZE / side, "depth_checked": frame.depth_checked,
        "body": {"pixels": area, "source": _bounds(xs, ys), "crop": _bounds(u, v)},
        "head": head,
    }
    if frame.demo_tick is not None:
        record.update(demo_tick=frame.demo_tick, tick_fraction=frame.tick - frame.demo_tick,
                      server_tick=frame.server_tick, visibility="rendered_matte",
                      camera_xyz=frame.eye, head_method="material_intersection")
    return rgba, record
