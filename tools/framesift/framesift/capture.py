"""Stream annotated frames from a locally rendered CounterStrike-Dataset match."""

from __future__ import annotations

import json
import math
import re
import struct
import sys
import warnings
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np

from .core import Frame, Target


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _head_index(bones):
    # Exact names only. Gear, IK helpers and neck joints must never become heads.
    indices = [i for i, name in enumerate(bones) if re.fullmatch(
        r"(?:valvebiped\.)?(?:bip(?:01)?_)?head(?:_?0|_?1)?",
        name.rsplit(":", 1)[-1], re.IGNORECASE)]
    return indices[0] if len(indices) == 1 else None


def _head_triangles(mesh, head):
    """Classify each triangle by the strongest joint across its three corners."""
    triangles = mesh["indices"].reshape(-1, 3)
    selected = np.zeros(len(triangles), dtype=bool)
    skeleton = np.asarray(mesh["bone_indices"])
    if head is None or head not in skeleton:
        return selected
    joint = mesh["joints"]
    weights = mesh["weights"]
    if not np.isfinite(weights).all() or (weights < 0).any():
        raise ValueError("Non-finite or negative skin weights")
    if (joint < 0).any() or (joint >= len(skeleton)).any():
        raise ValueError("Skin joint index outside the model palette")
    local = int(np.flatnonzero(skeleton == head)[0])
    touches = ((joint == local) & (weights > 0)).any(axis=1)[triangles].any(axis=1)
    corners = triangles[touches]
    if len(corners):
        totals = np.zeros((len(corners), len(skeleton)), dtype=np.float32)
        np.add.at(totals, (np.arange(len(corners))[:, None, None], joint[corners]), weights[corners])
        score = totals[:, local].copy()
        totals[:, local] = 0
        selected[touches] = score > totals.max(axis=1)
    return selected


def _camera(row):
    view = np.asarray(row["view_matrix"], dtype=float).reshape(4, 4)
    clip = np.asarray(row["projection"], dtype=float).reshape(4, 4) @ view
    if not np.isfinite(clip).all() or np.linalg.matrix_rank(clip) < 4:
        raise ValueError("Invalid capture camera")
    eye = np.linalg.solve(view, [0., 0., 0., 1.])
    if abs(eye[3]) < 1e-9:
        raise ValueError("Capture camera has no finite position")
    return eye[:3] / eye[3], clip


# The lower bits retain the player's POV ID plus two. All non-player geometry
# writes zero while still participating in the depth test.
_HEAD = 32
_BODY = 2

_VERTEX = """
    #version 330
    uniform mat4 clip;
    in vec3 xyz;
    #ifdef SKINNED
    uniform mat4 pose[128];
    in ivec4 palette;
    in vec4 weight;
    #endif
    void main() {
        vec4 v = vec4(xyz, 1.0);
        #ifdef SKINNED
        vec4 p = vec4(0.0);
        for (int i = 0; i < 4; ++i)
            p += weight[i] * (pose[palette[i]] * v);
        v = p;
        #endif
        gl_Position = clip * v;
        gl_Position.z = 2.0 * gl_Position.z - gl_Position.w;
    }
"""

_FRAGMENT = """
    #version 330
    uniform int part;
    uniform bool check_depth;
    uniform usampler2D recorded;
    out vec4 pixel;
    void main() {
        int id = part;
        if (check_depth && part != 0) {
            ivec2 p = ivec2(gl_FragCoord.xy);
            p.y = textureSize(recorded, 0).y - 1 - p.y;
            uint d = texelFetch(recorded, p, 0).r;
            // The replay exports D24 as D16. Require a surface at this
            // pixel, allowing two quantization steps for raster precision.
            if (d == 65535u || abs(gl_FragCoord.z * 65535.0 - float(d)) > 2.0)
                id = 0;
        }
        pixel = vec4(float(id) / 255.0, 0.0, 0.0, 1.0);
    }
"""


class _Renderer:
    """One offscreen depth buffer for the map and all animated world geometry."""

    def __init__(self, path, mesh, size, load_model):
        import moderngl
        self.path = path
        self.assets = {m["source_path"]: m for m in _json(path / "models.json")}
        self.load_model = load_model
        self.cache = {}
        self.size = size
        options = {"backend": "egl"} if sys.platform.startswith("linux") else {}
        self.gl = moderngl.create_standalone_context(require=330, **options)
        self.gl.gc_mode = "context_gc"
        try:
            self.canvas = self.gl.simple_framebuffer(size, components=1)
            self.recorded = self.gl.texture(size, 1, dtype="u2")
            self.recorded.filter = moderngl.NEAREST, moderngl.NEAREST
            self.recorded.use(0)
            self.gl.enable(moderngl.DEPTH_TEST)
            self.static = self.gl.program(vertex_shader=_VERTEX, fragment_shader=_FRAGMENT)
            self.skinned = self.gl.program(vertex_shader=_VERTEX.replace(
                "#version 330", "#version 330\n#define SKINNED"), fragment_shader=_FRAGMENT)
            self.map_vao = self._map(mesh)
            self.transforms = np.zeros((128, 4, 4), dtype="f4")
        except BaseException:
            self.close()
            raise

    def close(self):
        self.cache.clear()
        self.gl.release()

    def set_depth(self, frame):
        self.skinned["check_depth"].value = frame is not None
        if frame is not None:
            values = frame.to_ndarray()
            if (values.shape != self.size[::-1] or values.dtype != np.uint16 or
                    frame.is_corrupt):
                raise ValueError("Expected a complete D16 depth frame matching RGB dimensions")
            self.recorded.write(np.ascontiguousarray(values), alignment=1)

    def _map(self, mesh):
        data = memoryview(Path(mesh).read_bytes())
        if len(data) < 16 or data[:4] != b"AWMH":
            raise ValueError(f"Expected an Awpy .mesh file at {mesh}")
        vertices, faces = struct.unpack_from("<II", data, 8)
        split = 16 + 12 * vertices
        end = split + 12 * faces
        if not vertices or not faces or len(data) < end:
            raise ValueError("Empty or incomplete Awpy map")
        points = self.gl.buffer(data[16:split])
        faces = self.gl.buffer(data[split:end])
        return self.gl.vertex_array(self.static, [(points, "3f", "xyz")], faces)

    def _parts(self, actor):
        key = (actor.model, int(actor.mesh_group_mask))
        if key in self.cache:
            return self.cache[key]
        if actor.model not in self.assets:
            raise ValueError(f"Captured model missing from exported assets: {actor.model}")
        asset = self.assets[actor.model]
        head = _head_index(asset["bones"]) if actor.model.startswith("agents/") else None
        parts = []
        for piece in self.load_model(self.path, asset, key[1]):
            faces = piece["indices"].reshape(-1, 3)
            if not len(faces):
                continue
            is_head = _head_triangles(piece, head)
            ordered = np.concatenate([faces[~is_head], faces[is_head]]).astype("u4")
            vbo = [(self.gl.buffer(np.ascontiguousarray(piece[field])), fmt, attribute)
                   for field, fmt, attribute in (("positions", "3f", "xyz"),
                                                 ("weights", "4f", "weight"),
                                                 ("joints", "4i", "palette"))]
            vao = self.gl.vertex_array(self.skinned, vbo, self.gl.buffer(ordered))
            parts.append((vao, piece["bone_indices"], piece["inverse_bind"],
                          int((~is_head).sum()) * 3, int(is_head.sum()) * 3))
        if not parts:
            raise ValueError(f"No renderable mesh in {key}")
        self.cache[key] = parts
        return parts

    def _draw(self, actor, code):
        has_head = False
        for vao, indices, bind, body_count, head_count in self._parts(actor):
            matrices = actor.bones[indices] @ bind
            if not np.isfinite(matrices).all():
                raise ValueError(f"Invalid skin transforms for {actor.model}")
            self.transforms[:len(indices)] = matrices.transpose(0, 2, 1)
            self.skinned["pose"].write(self.transforms)
            if body_count:
                self.skinned["part"].value = code
                vao.render(vertices=body_count)
            if head_count:
                has_head = True
                self.skinned["part"].value = code | _HEAD if code else 0
                vao.render(first=body_count, vertices=head_count)
        return has_head

    def render(self, world, foreground, clip, overlay, players):
        self.canvas.use()
        self.canvas.clear(depth=1.)
        self.static["part"].value = 0
        self.static["clip"].write(clip.T.astype("f4").tobytes())
        self.map_vao.render()
        self.skinned["clip"].write(clip.T.astype("f4").tobytes())
        recognized = set()
        actors = defaultdict(list)
        for actor in world:
            code = 0
            if actor.model.startswith("agents/") and actor.player_slot:
                if actor.player_slot not in players:
                    raise ValueError(f"Unmapped player slot {actor.player_slot}")
                code = _BODY + players[actor.player_slot].pov
                actors[code].append(actor)
            if self._draw(actor, code) and code:
                recognized.add(code)
        if foreground:
            # A viewmodel obscures world pixels even at a different projection.
            # All of its triangles erase the label, so their draw order is immaterial.
            import moderngl
            self.gl.disable(moderngl.DEPTH_TEST)
            try:
                self.skinned["clip"].write(overlay.T.astype("f4").tobytes())
                for actor in foreground:
                    self._draw(actor, 0)
            finally:
                self.gl.enable(moderngl.DEPTH_TEST)
        pixels = self.canvas.read(components=1, alignment=1)
        labels = np.frombuffer(pixels, "u1").reshape(self.size[::-1])[::-1]
        return labels, recognized, actors

    def groups(self, actors):
        """Materialize joint samples for a visible enemy only."""
        points = {}
        for actor in actors:
            names = self.assets[actor.model]["bones"]
            if len(names) != len(actor.bones):
                raise ValueError(f"Joint order/count mismatch for {actor.model}")
            for name, point in zip(names, actor.bones[:, :3, 3].tolist()):
                if name:
                    points.setdefault(name, []).append(point)
        return points


@dataclass(frozen=True)
class _Player:
    pov: int
    side: str
    name: str
    death: int | None


def _rosters(rows):
    result = defaultdict(dict)
    for row in rows:
        squad = result[int(row["round_idx"])]
        pov, slot = int(row["pov_idx"]), int(row["player_slot"])
        side = row["team_side"]
        if not 0 <= pov < 10 or not 1 <= slot <= 255 or side not in ("T", "CT"):
            raise ValueError("Invalid POV, slot or team in clips.parquet")
        ident = str(row.get("steamid") or row.get("steam_id") or f"pov{pov:02d}")
        if slot in squad or any(p.pov == pov or p.name == ident for p in squad.values()):
            raise ValueError("Duplicate POV or player slot in one round")
        squad[slot] = _Player(pov, side, ident, row.get("death_tick"))
    return result


class _Effects:
    """Exclude uncertain samples using the match's recorded event windows."""

    def __init__(self, events):
        self.blinds = defaultdict(list)
        self.clouds = defaultdict(list)
        ends = {}
        for row in sorted(events, key=lambda e: e["tick"], reverse=True):
            r, tick = row["round_idx"], row["tick"]
            event = row["event"]
            entity = row.get("entity_id")
            if event == "player_blind" and row.get("player_id") is not None:
                seconds = row.get("blind_duration")
                if seconds is None or not math.isfinite(seconds):
                    warnings.warn("Flash event has no duration. Excluding the rest of this POV round.")
                    stop = math.inf
                else:
                    stop = tick + math.ceil(max(0., seconds) * 64)
                self.blinds[r, row["player_id"]].append((tick, stop))
            elif event == "smokegrenade_expired" and entity is not None:
                ends[r, entity] = tick
            elif event == "smokegrenade_detonate":
                center = np.asarray([row.get(f"event_{axis}") for axis in "xyz"], dtype=float)
                # Use the same conservative cloud dimensions as the dataset's visibility check.
                center[2] += 60.
                self.clouds[r].append((tick, ends.pop((r, entity), math.inf), center))

    def blind(self, r, pov, tick):
        return any(start <= tick < end for start, end in self.blinds[r, pov])

    def obscured(self, r, tick, eye, groups):
        for start, end, center in self.clouds[r]:
            if not start <= tick < end:
                continue
            points = [point for group in groups.values() for point in group]
            if not points or not np.isfinite(center).all():
                return True
            vectors = np.asarray(points) - eye
            lengths = np.maximum((vectors ** 2).sum(axis=1), 1e-12)
            along = np.clip((vectors @ (center - eye)) / lengths, 0., 1.)
            delta = eye + along[:, None] * vectors - center
            if ((delta ** 2).sum(axis=1) <= 144. ** 2).any():
                return True
        return False


def _targets(renderer, world, foreground, clip, overlay, roster, viewer, effects, r, tick, eye):
    if viewer.death is not None and viewer.death <= tick:
        return [], "dead"
    if effects.blind(r, viewer.pov, tick):
        return [], "flash"
    labels, recognized, actors = renderer.render(world, foreground, clip, overlay, roster)
    if not labels.any():
        return [], None
    present = np.bincount(labels.ravel(), minlength=64)
    targets = []
    smoky = False
    for player in roster.values():
        if player.side == viewer.side or (player.death is not None and player.death <= tick):
            continue
        code = _BODY + player.pov
        if not (present[code] or present[code | _HEAD]):
            continue
        joints = renderer.groups(actors[code])
        if effects.obscured(r, tick, eye, joints):
            smoky = True
            continue
        body = labels == code
        head = None
        if code in recognized:
            head = labels == (code | _HEAD)
            body |= head
        targets.append(Target(player=player.name, visible=body, head=head, groups=joints))
    return targets, ("smoke_partial" if targets else "smoke") if smoky else None


def _cameras(rows, count):
    cameras = defaultdict(dict)
    for row in rows:
        index, kind = row["frame_idx"], row["camera_kind"]
        if not 0 <= index < count or kind in cameras[index] or kind not in {"pov", "viewmodel"}:
            raise ValueError("Invalid or duplicate camera frame")
        cameras[index][kind] = row
    if len(cameras) != count or any(len(pair) != 2 for pair in cameras.values()):
        raise ValueError("Expected one POV and one viewmodel camera per frame")
    return cameras


def _aligned(rgb, poses, cameras, count):
    previous = None
    for index, (video, pose) in enumerate(zip(rgb, poses, strict=True)):
        frame, captures, world, foreground = pose
        if index >= count or index != frame:
            raise ValueError(f"RGB / pose frame mismatch at {index}")
        pair = cameras[index]
        capture = int(pair["pov"]["capture_frame_id"])
        if (not len(captures) or not np.all(captures == capture)
                or pair["viewmodel"]["capture_frame_id"] != capture):
            raise ValueError(f"Camera / pose capture ID mismatch at {index}")
        if previous is not None and capture != previous + 1:
            raise ValueError(f"Nonconsecutive capture frame IDs at {index}")
        previous = capture
        yield index, capture, video, pair, world, foreground
    if previous is None or index + 1 != count:
        raise ValueError(f"Capture length differs from metadata ({count} frames expected)")


def _paired(stream, depth, fps):
    if depth is None:
        for sample in stream:
            yield sample, None
        return
    for sample, plane in zip(stream, depth, strict=True):
        i = sample[0]
        if plane.time is None:
            raise ValueError(f"Missing depth timestamp at {i}")
        if i == 0:
            first = plane.time
        if abs(plane.time - first - i / fps) > .00101:
            raise ValueError(f"Depth timestamp mismatch at {i}")
        yield sample, plane


def iter_frames(match_dir: Path, assets: Path, map_mesh: Path, *, stride=1) -> Iterator[Frame]:
    """Read one prepared match, in round, player and decoded video order."""
    if not isinstance(stride, int) or stride < 1:
        raise ValueError("stride must be a positive integer")
    try:
        import av
        import pyarrow.parquet as pq
        from dataset.annotations.masks.mask_models import load_model
        from dataset.annotations.masks.masks import _pose_frames
    except ImportError as exc:
        raise RuntimeError("Capture requires CounterStrike-Dataset with its dataset and masks "
                           "extras on PYTHONPATH. See CAPTURE.md.") from exc

    match_dir, assets, map_mesh = map(Path, (match_dir, assets, map_mesh))
    rows = pq.ParquetFile(match_dir / "clips.parquet").read().to_pylist()
    if not rows or len({(row["match_id"], row["map"]) for row in rows}) != 1:
        raise ValueError("Expected clips from exactly one match and map")
    rosters = _rosters(rows)
    events = match_dir / "events.parquet"
    if events.exists():
        effects = _Effects(pq.ParquetFile(events).read().to_pylist())
    else:
        warnings.warn("Missing events.parquet. Smoke and flash filtering is unavailable.")
        effects = _Effects([])
    build = _json(assets / "assets.json").get("game_build", {}) if (assets / "assets.json").exists() else {}
    renderer = None
    try:
        for row in sorted(rows, key=lambda item: (item["round_idx"], item["pov_idx"])):
            r, pov = row["round_idx"], row["pov_idx"]
            roster = rosters[r]
            viewer = roster[row["player_slot"]]
            folder = match_dir / f"round={r:03d}" / f"pov={pov:02d}"
            metadata = _json(folder / "metadata.json")
            for key in ("match_id", "pov_idx", "round_idx", "team_side"):
                if metadata.get(key, row[key]) != row[key]:
                    raise ValueError(f"Clip {folder} has mismatched {key}")
            for key in ("patch_version", "source_revision"):
                if key in build and str(metadata.get("game_build", {}).get(key)) != str(build[key]):
                    raise ValueError(f"Clip {folder} requires assets for its recorded {key}")
            fps = metadata["fps"]
            count = metadata["frames"]
            size = metadata["width"], metadata["height"]
            if (metadata.get("status", "complete") != "complete" or count <= 0 or
                    not isinstance(fps, int) or fps < 1 or 64 % fps or
                    metadata.get("frame_tick_stride", 64 // fps) != 64 // fps):
                raise ValueError(f"Invalid capture timing or status at {folder}")
            if renderer is None or renderer.size != size:
                if renderer is not None:
                    renderer.close()
                    renderer = None
                renderer = _Renderer(assets, map_mesh, size, load_model)
            sequence = f"{row['match_id']}-r{r:03d}-p{pov:02d}"
            cameras = _cameras(pq.ParquetFile(folder / "cameras.parquet").read().to_pylist(), count)
            with ExitStack() as files:
                source = files.enter_context(av.open(str(folder / "rgb.mp4")))
                poses = files.enter_context(pq.ParquetFile(folder / "poses.parquet"))
                depth = None
                depth_path = folder / "depth.mkv"
                if depth_path.is_file() or metadata.get("depth") or metadata.get("render_config", {}).get("capture_depth"):
                    depth = files.enter_context(av.open(str(depth_path))).decode(video=0)
                stream = _aligned(source.decode(video=0), _pose_frames(poses), cameras, count)
                for sample, plane in _paired(stream, depth, fps):
                    idx, capture, video, pair, world, foreground = sample
                    if (video.width, video.height) != size or video.is_corrupt:
                        raise ValueError(f"Invalid RGB frame at {folder}")
                    if idx % stride:
                        continue
                    renderer.set_depth(plane)
                    eye, clip = _camera(pair["pov"])
                    _, overlay = _camera(pair["viewmodel"])
                    tick = metadata["frame0_tick"] + idx * (64 // fps)
                    targets, skip = _targets(renderer, world, foreground, clip, overlay, roster,
                                             viewer, effects, r, tick, eye)
                    yield Frame(frame_id=capture, pov=viewer.name, sequence=sequence,
                                rgb=video.to_ndarray(format="rgb24"), targets=targets, tick=tick,
                                eye=eye.tolist(), clip_from_world=clip.tolist(), skip_reason=skip,
                                depth_checked=plane is not None)
    finally:
        if renderer is not None:
            renderer.close()
