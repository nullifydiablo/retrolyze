"""Round-trip the Windows recorder's FFV1 streams without launching CS2."""

import json
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image

from framesift.export import export
from framesift.raycast import TriangleScene
from framesift.winframes import decode, frames, visible_frame
from framesift.winplan import Clip

try:
    import av
except ImportError:
    av = None


def _job():
    viewer = Clip(1, 0, 1, "100", "CT", 100, 200, blind_intervals=((101, 102),))
    enemies = [Clip(1, i, i + 1, str(100 + i), "T", 100, 200) for i in (1, 2)]
    return SimpleNamespace(key="r001_p00", viewer=viewer, enemies=enemies, start=100, end=200)


def _record(tick):
    return {"tick": tick, "valid": True, "eye": [0, 0, 60], "subjects": [
        {"alive": True, "origin": [1000, 0, 0], "eye": [1000, 0, 60],
         "attachments": {"test": [1000, 2, 30]}},
        {"alive": True, "origin": [0, 1000, 0], "eye": [0, 1000, 60]},
    ]}


def _planes(count):
    # Two partially overlapping silhouettes, one with a detached visible patch.
    shape = (count, 24, 32)
    images = {name: np.zeros(shape, np.uint8)
              for name in ("body0", "body1", "head", "viewmodel", "particlesblack", "particleswhite")}
    rgb = np.zeros((*shape, 3), np.uint8)
    rgb[...] = (16, 92, 213)
    rgb[..., 0] += np.arange(count, dtype=np.uint8)[:, None, None]
    images["rgb"] = rgb
    images["body0"][:, 2:6, 2:6] = 255
    images["body0"][:, 17, 17] = 128
    images["body1"][:, 4:8, 4:8] = 255
    images["head"][:, 2, 2:6] = 255
    images["viewmodel"][:, 2, 2] = 128
    images["particleswhite"][:] = 255
    images["particlesblack"][:, 2, 3] = 128
    images["particlesblack"][:, 2, 4] = 127
    return images


def _encode(take, layers, shift=None):
    for name, values in layers.items():
        path = take / name / "video.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with av.open(str(path), "w", format="matroska") as out:
            codec = out.add_stream("ffv1", rate=64)
            codec.height, codec.width = values.shape[1:3]
            codec.pix_fmt = "bgr0" if name == "rgb" else "gray"
            codec.thread_count = 1
            for i, array in enumerate(values):
                frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(array),
                                                   format="rgb24" if name == "rgb" else "gray")
                frame.time_base = Fraction(1, 64)
                frame.pts = i + int(name == shift and i >= 1)
                out.mux(codec.encode(frame))
            out.mux(codec.encode())


class TestWindowsLayers(unittest.TestCase):
    def setUp(self):
        self.job = _job()
        self.meta = _record(100.25)
        self.images = {k: v[0] for k, v in _planes(1).items()}
        self.rgb = self.images.pop("rgb")

    def frame(self, smokes=()):
        return visible_frame(self.job, 7, self.meta, self.rgb, self.images, smokes)

    def test_only_unambiguous_visible_pixels(self):
        one, two = self.frame().targets
        self.assertEqual([one.player, two.player], ["pov01", "pov02"])
        self.assertEqual([int(one.visible.sum()), int(two.visible.sum())], [11, 12])
        self.assertFalse(np.any(one.visible & two.visible))
        self.assertFalse(one.visible[4:6, 4:6].any() or two.visible[4:6, 4:6].any())
        self.assertEqual(np.argwhere(one.head).tolist(), [[2, 4], [2, 5]])
        self.assertIsNone(two.head)
        self.assertEqual(one.groups["test"], [[1000, 2, 30]])

    def test_living_opponents_only(self):
        self.meta["subjects"][0]["alive"] = False
        self.job.enemies[1] = Clip(1, 2, 3, "102", "CT", 100, 200)
        self.assertFalse(self.frame().targets)
        self.meta["subjects"] = [None, None]
        self.assertFalse(self.frame().targets)
        self.meta["subjects"] = []
        with self.assertRaisesRegex(ValueError, "roster"):
            self.frame()

    def test_smoke_intersection_and_expiry(self):
        smoke = {"start": 100, "end": 101, "center": [500, 0, 60]}
        result = self.frame([smoke])
        self.assertEqual(result.skip_reason, "smoke_partial")
        self.assertEqual([t.player for t in result.targets], ["pov02"])
        smoke["center"] = [0, 0, 60]
        self.assertEqual(self.frame([smoke]).skip_reason, "smoke")
        smoke["end"] = self.meta["tick"]
        self.assertEqual(len(self.frame([smoke]).targets), 2)

    def test_invalid_and_outside_clock(self):
        self.meta["tick"] = self.job.end
        self.assertEqual(self.frame().skip_reason, "outside_view")
        self.meta["tick"] = float("nan")
        with self.assertRaisesRegex(ValueError, "demo time"):
            self.frame()


@unittest.skipIf(av is None, "PyAV is required to round-trip the Windows recorder")
class TestWindowsRecording(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.take = Path(temp.name) / "Local take"
        self.metadata = [_record(t) for t in (99.5, 100.5, 101.5, 102.5)]
        self.job = _job()

    def read(self, **kwargs):
        return frames(self.take, self.job, self.metadata, [], timeout=0, **kwargs)

    def test_ffv1_to_aligned_crops(self):
        layers = _planes(4)
        for i, row in enumerate(self.metadata):
            row.update(index=i, demoTick=int(row["tick"]), width=32, height=24)
        _encode(self.take, layers)
        result = list(self.read())
        self.assertEqual([f.frame_id for f in result], list(range(4)))
        self.assertEqual([f.tick for f in result], [99.5, 100.5, 101.5, 102.5])
        self.assertEqual([f.skip_reason for f in result], ["outside_view", None, "flash", None])
        np.testing.assert_array_equal(np.stack([f.rgb for f in result]), layers["rgb"])
        out = self.take.parent / "crops"
        summary = export(iter(result), out, scene=TriangleScene([]))
        self.assertEqual((summary["frames"], summary["crops"]), (4, 4))
        rows = [json.loads(s) for s in (out / "annotations.jsonl").read_text().splitlines()]
        self.assertEqual([r["frame_id"] for r in rows], [1, 1, 3, 3])
        self.assertEqual(rows[0]["body"]["pixels"], 11)
        self.assertEqual(rows[0]["demo_tick"], 100)
        self.assertEqual(rows[0]["tick_fraction"], .5)
        self.assertEqual(rows[0]["rays"]["points_xyz"]["test"], [[1000, 2, 30]])
        self.assertEqual(rows[0]["head"]["source"]["xywh"], [4, 2, 2, 1])
        self.assertEqual(rows[1]["head"]["state"], "unknown")
        self.assertTrue(rows[0]["rays"]["groups"]["test"]["any_visible"])
        left, top, _, _ = rows[0]["window_xywh"]
        source = np.s_[-top:24-top, -left:32-left]
        with Image.open(out / rows[0]["image"]) as png:
            context = np.array(png)
        self.assertEqual(context.shape, (128, 128, 3))
        np.testing.assert_array_equal(context[source], layers["rgb"][1])
        with Image.open(out / rows[0]["cutout"]) as png:
            pixels = np.array(png)
        self.assertEqual(pixels.shape, (128, 128, 4))
        np.testing.assert_array_equal(pixels[source][..., 3] > 0, result[1].targets[0].visible)
        shown = pixels[pixels[..., 3] > 0]
        self.assertEqual(len(shown), 11)
        self.assertTrue(np.all(shown == [17, 92, 213, 255]))

    def test_missing_layer(self):
        layers = _planes(4)
        del layers["head"]
        _encode(self.take, layers)
        with self.assertRaisesRegex(ValueError, "head"):
            list(self.read())

    def test_short_matte(self):
        layers = _planes(4)
        layers["body1"] = layers["body1"][:-1]
        _encode(self.take, layers)
        with self.assertRaises(ValueError):
            list(self.read())

    def test_time_shift_in_one_matte(self):
        _encode(self.take, _planes(4), shift="particleswhite")
        with self.assertRaisesRegex(ValueError, "presentation time"):
            list(self.read())

    def test_wrong_resolution(self):
        layers = _planes(4)
        layers["viewmodel"] = layers["viewmodel"][:, :, :-2]
        _encode(self.take, layers)
        with self.assertRaisesRegex(ValueError, "resolution"):
            list(self.read())

    def test_camera_match(self):
        _encode(self.take, _planes(4))
        self.metadata[0]["width"] = 33
        with self.assertRaisesRegex(ValueError, "resolution"):
            list(self.read())
        self.metadata[0].update(width=32, index=1)
        with self.assertRaisesRegex(ValueError, "frame index"):
            list(self.read())

    def test_clock_and_cancellation_guards(self):
        _encode(self.take, _planes(4))
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(InterruptedError):
            list(self.read(cancelled=cancelled))
        self.metadata[3]["tick"] = 100
        with self.assertRaisesRegex(ValueError, "backwards"):
            list(self.read())
        for record in self.metadata:
            record["valid"] = False
        with self.assertRaisesRegex(ValueError, "No frames"):
            list(self.read())
        with self.assertRaises(ValueError):
            list(decode(self.take, 2, self.metadata[:-1], timeout=0))


if __name__ == "__main__":
    unittest.main()
