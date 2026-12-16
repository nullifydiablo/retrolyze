"""Unit checks and an optional real OpenGL/video/Parquet fixture."""

import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from framesift.capture import (
    _Effects, _aligned, _camera, _cameras, _head_index, _head_triangles, _rosters,
    _targets, iter_frames,
)


def _roster_rows():
    return [dict(round_idx=r, player_slot=slot, pov_idx=pov, team_side=side,
                 match_id="test", map="test", death_tick=None)
            for r in range(2) for slot, pov, side in (
                (7, 0, "CT" if r else "T"), (3, 1, "T" if r else "CT"))]


class CaptureTests(unittest.TestCase):
    def test_per_round_side_and_invalid_duplicate(self):
        rows = _roster_rows()
        roster = _rosters(rows)
        self.assertEqual(roster[0][7].name, roster[1][7].name)
        self.assertNotEqual(roster[0][7].side, roster[1][7].side)
        with self.assertRaises(ValueError):
            _rosters(rows + [rows[0]])

    def test_dominant_joint_and_reordered_skin(self):
        # Palette index 0 in the glTF is skeleton index 1 in the capture.
        mesh = dict(indices=np.arange(9), bone_indices=[1, 0],
                    joints=np.array([[0, 1, 0, 0]] * 9),
                    weights=np.array([[w, 1-w, 0., 0.] for w in
                                      [1, 1, .1, .5, .5, .5, .1, .1, .6]]))
        head = _head_index(["spine", "head_0", "headgear"])
        self.assertEqual(head, 1)
        self.assertEqual(_head_triangles(mesh, head).tolist(), [True, False, False])
        self.assertIsNone(_head_index(["neck", "headgear"]))
        self.assertIsNone(_head_index(["head", "head_0"]))
        self.assertFalse(_head_triangles(mesh, None).any())

    def test_eye_and_camera_pose_sync(self):
        view = np.eye(4)
        view[:3, 3] = [-3, 4, -5]
        pair = [dict(frame_idx=0, capture_frame_id=9, camera_kind=name,
                     view_matrix=view.ravel(), projection=np.eye(4).ravel())
                for name in ("pov", "viewmodel")]
        cams = _cameras(pair, 1)
        eye, matrix = _camera(cams[0]["pov"])
        np.testing.assert_allclose(eye, [3, -4, 5])
        np.testing.assert_allclose(matrix, view)
        with self.assertRaisesRegex(ValueError, "capture ID"):
            list(_aligned([None], [(0, np.array([9, 8]), [], [])], cams, 1))
        with self.assertRaisesRegex(ValueError, "length"):
            list(_aligned([], [], cams, 1))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _cameras(pair + pair, 1)

    def test_cloud_does_not_block_targets_in_front_and_flash_is_per_pov(self):
        events = [dict(round_idx=0, event="smokegrenade_detonate", entity_id=7, tick=15,
                       event_x=500, event_y=0, event_z=-60),
                  dict(round_idx=0, event="smokegrenade_expired", entity_id=7, tick=60),
                  dict(round_idx=0, event="player_blind", player_id=0, tick=10, blind_duration=.5)]
        effects = _Effects(events)
        self.assertFalse(effects.blind(0, 1, 10))
        self.assertTrue(effects.blind(0, 0, 41))
        self.assertFalse(effects.blind(0, 0, 42))
        eye = np.zeros(3)
        self.assertTrue(effects.obscured(0, 59, eye, {"head": [[999, 0, 0]]}))
        self.assertFalse(effects.obscured(0, 59, eye, {"head": [[200, 0, 0]]}))
        self.assertFalse(effects.obscured(0, 60, eye, {"head": [[999, 0, 0]]}))

    def test_unknown_is_distinct_from_fully_occluded_and_friendly(self):
        class Labels:
            def render(self, *_):
                return np.array([[2, 3]], dtype="u1"), set(), {3: []}

            def groups(self, actors):
                return {}
        roster = _rosters(_roster_rows())[0]
        targets, skip = _targets(Labels(), (), (), None, None, roster, roster[7], _Effects([]),
                                 0, 100, np.zeros(3))
        self.assertIsNone(skip)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0].visible.tolist(), [[False, True]])
        self.assertIsNone(targets[0].head)

    def test_smoke_does_not_remove_player_in_front(self):
        class Labels:
            def render(self, *_):
                return np.array([[3, 4]], dtype="u1"), set(), {3: 999, 4: 150}

            def groups(self, distance):
                return {"head": [[distance, 0., 0.]]}

        roster = _rosters(_roster_rows() + [dict(round_idx=0, player_slot=9, pov_idx=2,
                                                 team_side="CT")])[0]
        effects = _Effects([dict(round_idx=0, event="smokegrenade_detonate", entity_id=7,
                                 tick=15, event_x=500, event_y=0, event_z=-60)])
        targets, skip = _targets(Labels(), (), (), None, None, roster, roster[7], effects,
                                 0, 100, np.zeros(3))
        self.assertEqual(skip, "smoke_partial")
        self.assertEqual([target.player for target in targets], ["pov02"])


def _fixture_assets(folder):
    """Two synthetic skinned quads. A wall blocks the left half of the view."""
    assets = folder / "assets"
    assets.mkdir()
    bones = ["spine", "head"]
    model = dict(bones=bones, asset_file="figure.gltf", source_path="agents/figure", meshes=[])
    (folder / "models.json").write_text(json.dumps([model]))
    content = bytearray()
    views, accessors = [], []

    def add(data, kind, dtype="f4"):
        block = np.asarray(data, dtype=dtype)
        key = len(views)
        views.append(dict(buffer=0, byteOffset=len(content), byteLength=block.nbytes))
        content.extend(block.tobytes())
        accessors.append(dict(bufferView=key, componentType=5126 if dtype == "f4" else 5125,
                              count=len(block), type=kind))
        return key

    positions = [[x, y, .6] for width, bottom in ((.5, -.5), (.25, 0.))
                 for y in (bottom, bottom + .5) for x in (-width, width)]
    fields = dict(POSITION=add(positions, "VEC3"),
                  JOINTS_0=add([[i // 4, 0, 0, 0] for i in range(8)], "VEC4", "u4"),
                  WEIGHTS_0=add([[1, 0, 0, 0]] * 8, "VEC4"))
    indices = add([0, 1, 2, 1, 3, 2, 4, 5, 6, 5, 7, 6], "SCALAR", "u4")
    skin = dict(joints=[0, 1], inverseBindMatrices=add([np.eye(4)] * 2, "MAT4"))
    gltf = dict(nodes=[dict(name=name) for name in bones] + [dict(mesh=0, skin=0)],
                buffers=[dict(uri="samples.bin", byteLength=len(content))], bufferViews=views,
                accessors=accessors, skins=[skin],
                meshes=[dict(primitives=[dict(attributes=fields, indices=indices)])])
    (assets / "figure.gltf").write_text(json.dumps(gltf))
    (assets / "samples.bin").write_bytes(content)
    wall = np.array([[x, y, .25] for y in (-1., 1.) for x in (-1., 0.)], "f4")
    (folder / "test.mesh").write_bytes(struct.pack("<4sIII", b"AWMH", 1, 4, 2) +
                                       wall.tobytes() + np.array([0, 1, 2, 1, 3, 2], "u4").tobytes())


def _fixture_clip(folder, observer_slot):
    import av
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps(
        dict(width=64, height=64, frames=3, fps=32, frame0_tick=120)))
    cameras, poses = [], []
    identity = np.eye(4).ravel().tolist()

    def bone(dx):
        return dict(position=[dx, 0., 0.], rotation=[0., 0., 0., 1.], scale=.0254)

    with av.open(str(folder / "rgb.mp4"), mode="w") as output:
        stream = output.add_stream("mpeg4", rate=32)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        for index in range(3):
            pixels = np.full((64, 64, 3), 40 + 60 * index, dtype=np.uint8)
            for packet in stream.encode(av.VideoFrame.from_ndarray(pixels, format="rgb24")):
                output.mux(packet)
            ids = dict(frame_idx=index, capture_frame_id=index + 31)
            for kind in ("pov", "viewmodel"):
                cameras.append(dict(**ids, camera_kind=kind, view_matrix=identity, projection=identity))
            poses.append(dict(**ids, draw_enabled=True, viewmodel=False, model="agents/figure",
                              mesh_group_mask=1, player_slot=10 - observer_slot,
                              bones=[bone(0.), bone(-.5 if index == 1 else 0.)]))
            if index == 2:
                poses.append(dict(**ids, draw_enabled=True, viewmodel=True, model="agents/figure",
                                  mesh_group_mask=1, player_slot=observer_slot, bones=[bone(0.), bone(0.)]))
        for packet in stream.encode():
            output.mux(packet)
    pq.write_table(pa.Table.from_pylist(cameras), folder / "cameras.parquet")
    pq.write_table(pa.Table.from_pylist(poses), folder / "poses.parquet")


@unittest.skipUnless(os.environ.get("FRAMESIFT_GPU_TEST") == "1",
                     "Set FRAMESIFT_GPU_TEST=1 with the dataset, PyAV and OpenGL installed")
class GpuCaptureTests(unittest.TestCase):
    def test_two_rounds_two_povs_animated_head_wall_and_foreground(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from PIL import Image
        from framesift.export import export
        from framesift.raycast import TriangleScene

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _fixture_assets(root)
            rows = _roster_rows()
            pq.write_table(pa.Table.from_pylist(rows), root / "clips.parquet")
            pq.write_table(pa.Table.from_pylist([dict(round_idx=0, event="round_start", tick=100)]),
                           root / "events.parquet")
            for row in rows:
                clip = root / f"round={row['round_idx']:03d}" / f"pov={row['pov_idx']:02d}"
                _fixture_clip(clip, row["player_slot"])
            frames = list(iter_frames(root, root, root / "test.mesh"))
            self.assertEqual(len(frames), 12)
            self.assertEqual(len({f.sequence for f in frames}), 4)
            for index in range(0, len(frames), 3):
                still, duck, obscured = frames[index:index+3]
                self.assertEqual([still.frame_id, duck.frame_id, obscured.frame_id], [31, 32, 33])
                self.assertEqual([still.tick, duck.tick, obscured.tick], [120, 122, 124])
                self.assertLess(still.rgb.mean(), duck.rgb.mean())
                self.assertEqual(len(still.targets), 1)
                target = still.targets[0]
                self.assertNotEqual(target.player, still.pov)
                self.assertEqual(target.visible.sum(), 384)
                self.assertEqual(target.head.sum(), 128)
                self.assertTrue(target.head[16:32, 32:40].all())
                self.assertFalse(target.visible[:, :32].any())
                self.assertEqual(duck.targets[0].visible.sum(), 256)
                self.assertFalse(duck.targets[0].head.any())
                self.assertEqual(duck.targets[0].groups["head"], [[-.5, 0., 0.]])
                self.assertEqual(obscured.targets, [])
            self.assertEqual(len(list(iter_frames(root, root, root / "test.mesh", stride=2))), 8)
            out = root / "samples"
            summary = export(frames, out, TriangleScene([]))
            self.assertEqual(summary["crops"], 8)
            self.assertEqual(summary["head_states"], {"visible": 4, "hidden": 4})
            first = json.loads((out / "annotations.jsonl").read_text().splitlines()[0])
            self.assertEqual(first["head"]["source"]["xywh"], [32, 16, 8, 16])
            self.assertIn("head", first["rays"]["groups"])
            left, top, _, _ = first["window_xywh"]
            source = np.s_[-top:64-top, -left:64-left]
            with Image.open(out / first["image"]) as image:
                self.assertEqual((image.size, image.mode), ((128, 128), "RGB"))
                np.testing.assert_array_equal(np.asarray(image)[source], frames[0].rgb)
            with Image.open(out / first["cutout"]) as image:
                self.assertEqual((image.size, image.mode), ((128, 128), "RGBA"))
                alpha = np.asarray(image)[..., 3]
                self.assertEqual(np.count_nonzero(alpha), 384)
                np.testing.assert_array_equal(alpha[source] > 0, frames[0].targets[0].visible)
