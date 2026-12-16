"""Decode one closed Windows replay take. Match all image planes by frame and timestamp."""

from __future__ import annotations

from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

import numpy as np

from .core import Frame, Target
from .winrays import obscured_by_smoke, player_groups


def _planes(count):
    return ["rgb", "head", "viewmodel", "particlesblack", "particleswhite",
            *(f"body{i}" for i in range(count))]


def _closed(path):
    """FFmpeg may still be finalising indexed MKV output after the end callback."""
    try:
        if path.stat().st_size < 100:
            return False
        # A rename would be destructive. Query exclusive read access on Windows instead.
        import sys
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            create = k.CreateFileW
            create.restype = wintypes.HANDLE
            create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
            h = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
            if h == ctypes.c_void_p(-1).value:
                return False
            k.CloseHandle(wintypes.HANDLE(h))
        return True
    except OSError:
        return False


def _video(container, color, fps):
    stream = container.streams.video[0]
    stream.thread_count = 1
    for n, video in enumerate(container.decode(stream)):
        if video.is_corrupt or video.time is None:
            raise ValueError("The renderer returned an invalid video frame")
        # Matroska timestamps round to milliseconds.
        if abs(video.time - n / fps) > .00105:
            raise ValueError(f"Unexpected presentation time on frame {n}: {video.time}")
        yield video.to_ndarray(format="rgb24" if color else "gray")


def decode(take: Path, n_enemies, metadata, fps=64, timeout=45):
    import av

    names = _planes(n_enemies)
    paths = {name: take / name / "video.mkv" for name in names}
    deadline = time.monotonic() + timeout
    while waiting := [name for name, path in paths.items() if not _closed(path)]:
        if time.monotonic() >= deadline:
            raise ValueError("Missing or incomplete recording layers: " + ", ".join(waiting))
        time.sleep(.2)
    with ExitStack() as stack:
        planes = [_video(stack.enter_context(av.open(str(path))), name == "rgb", fps)
                  for name, path in paths.items()]
        # Independent lossless streams can decode in parallel. Keep the queue
        # bounded to a single lookahead even for a long match.
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(planes)))
        def read():
            return [pool.submit(next, layer, None) for layer in planes]

        pending = read()
        for index, meta in enumerate(metadata):
            rgb, *masks = [task.result() for task in pending]
            if rgb is None or any(mask is None for mask in masks):
                raise ValueError(f"Recording layer ended before frame {index}")
            if meta.get("index", index) != index:
                raise ValueError("Camera frame index does not match the video")
            if (meta.get("width", rgb.shape[1]), meta.get("height", rgb.shape[0])) != rgb.shape[1::-1]:
                raise ValueError("Recorded camera and video resolution differ")
            if any(mask.shape != rgb.shape[:2] for mask in masks):
                raise ValueError("Matte resolution differs from the main recording")
            pending = read()
            yield index, meta, rgb, dict(zip(names[1:], masks, strict=True))
        if any(task.result() is not None for task in pending):
            raise ValueError("Recording contains frames without camera samples")


def visible_frame(job, idx, meta, rgb, masks, smokes):
    viewer = job.viewer
    tick = float(meta["tick"])
    if not np.isfinite(tick):
        raise ValueError("Invalid demo time")
    frame = Frame(idx, f"pov{viewer.pov_idx:02d}", job.key, rgb, [], tick, meta["eye"])
    if "demoTick" in meta:
        frame.demo_tick = int(meta["demoTick"])
        if viewer.server_tick_offset is not None:
            frame.server_tick = viewer.server_tick(frame.demo_tick)
    if not meta.get("valid", False) or not job.start <= tick < job.end:
        frame.skip_reason = "outside_view"
        return frame
    if not viewer.usable(tick):
        frame.skip_reason = "flash"
        return frame
    subjects = meta["subjects"]
    if len(subjects) != len(job.enemies):
        raise ValueError("POV and subject roster disagree")
    # An opaque particle gives identical black- and white-background pixels.
    # Half-coverage is the minimum for an unambiguous foreground sample.
    clear = ((masks["particleswhite"].astype(np.int16) - masks["particlesblack"] >= 128)
             & (masks["viewmodel"] < 128))
    active = [[*s["center"], 144.] for s in smokes if s["start"] <= tick < s["end"]]
    present = []
    for i, (other, actor) in enumerate(zip(job.enemies, subjects, strict=True)):
        if (not actor or not actor.get("alive") or other.team_side == viewer.team_side
                or not other.start_tick <= tick < other.end_tick):
            continue
        plane = masks[f"body{i}"]
        if not plane.any():
            continue
        visible = (plane >= 128) & clear
        if visible.any():
            present.append((other, actor, visible))
    # Rendering artifacts on overlapping mattes are ambiguous. Never label the
    # same pixel as part of two different players.
    if len(present) > 1:
        unique = np.sum([entry[2] for entry in present], axis=0, dtype=np.uint8) == 1
        for _, _, mask in present:
            mask &= unique
    for other, actor, mask in present:
        groups = player_groups(actor)
        if active and (not groups or obscured_by_smoke(frame.eye, groups, active)):
            frame.skip_reason = "smoke"
            continue
        head = mask & (masks["head"] >= 128)
        # A material group can be absent on an unfamiliar skin. An empty
        # layer cannot distinguish this from actual occlusion.
        frame.targets.append(Target(f"pov{other.pov_idx:02d}", mask,
                                    head if head.any() else None, groups))
    if frame.targets and frame.skip_reason == "smoke":
        frame.skip_reason = "smoke_partial"
    return frame


def frames(take, job, metadata, smokes, cancelled=None, timeout=45):
    last = None
    matched = 0
    for idx, meta, rgb, layers in decode(take, len(job.enemies), metadata, timeout=timeout):
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("Stopped")
        frame = visible_frame(job, idx, meta, rgb, layers, smokes)
        if frame.skip_reason != "outside_view":
            if last is not None and frame.tick < last:
                raise ValueError("Replay clock moved backwards within a take")
            last = frame.tick
            matched += 1
        yield frame
    if matched == 0:
        raise ValueError("No frames matched this POV. Check the replay and the HLAE recording log.")
