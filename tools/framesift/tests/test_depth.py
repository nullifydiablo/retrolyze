"""Verify the optional captured scene depth path against a synthetic occluder."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np

from framesift.capture import _paired
from test_capture import _fixture_assets, _fixture_clip, _roster_rows


class SyncTests(unittest.TestCase):
    def test_depth_drift_or_truncation_stops_the_run(self):
        frames = [(0,), (1,)]
        first = SimpleNamespace(time=0.)
        with self.assertRaisesRegex(ValueError, "timestamp mismatch"):
            list(_paired(frames, [first, SimpleNamespace(time=.06)], 32))
        with self.assertRaises(ValueError):
            list(_paired(frames, [first], 32))


@unittest.skipUnless(os.environ.get("FRAMESIFT_GPU_TEST") == "1", "Requires the renderer test environment")
class DepthTests(unittest.TestCase):
    def test_dynamic_cover_and_intersection_with_map(self):
        import av
        import pyarrow as pa
        import pyarrow.parquet as pq
        from framesift.capture import iter_frames
        from framesift.export import export
        from framesift.raycast import AwpyScene

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _fixture_assets(root)
            rows = _roster_rows()[:2]
            pq.write_table(pa.Table.from_pylist(rows), root / "clips.parquet")
            pq.write_table(pa.Table.from_pylist([dict(round_idx=0, event="round_start", tick=100)]),
                           root / "events.parquet")
            for row in rows:
                clip = root / f"round=000/pov={row['pov_idx']:02d}"
                _fixture_clip(clip, row["player_slot"])
                with av.open(str(clip / "depth.mkv"), mode="w") as stream:
                    channel = stream.add_stream("ffv1", rate=32)
                    channel.width = channel.height = 64
                    channel.pix_fmt = "gray16le"
                    for i in range(3):
                        # On frame 0 a moving foreground object hides the head
                        # and another cuts into the torso. Frame 1 is all clear depth.
                        z = np.full((64, 64), round(.6 * 65535), np.uint16)
                        if i == 0:
                            z[:32] = 10000
                            z[:, 40:] = 10000
                        elif i == 1:
                            z.fill(65535)
                        img = av.VideoFrame.from_ndarray(z, format="gray16le")
                        img.pts = i
                        for packet in channel.encode(img):
                            stream.mux(packet)
                    for packet in channel.encode():
                        stream.mux(packet)
            out = root / "out"
            stats = export(iter_frames(root, root, root / "test.mesh"), out, AwpyScene(root / "test.mesh"))
            self.assertEqual(stats["frames"], 6)
            self.assertEqual(stats["crops"], 2)
            for line in (out / "annotations.jsonl").read_text().splitlines():
                item = json.loads(line)
                self.assertEqual(item["body"]["source"]["xywh"], [32, 32, 8, 16])
                self.assertEqual(item["body"]["pixels"], 128)
                self.assertTrue(item["depth_checked"])
                self.assertEqual(item["head"]["state"], "hidden")
                self.assertIn("head", item["rays"]["groups"])
