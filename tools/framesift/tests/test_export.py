import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from framesift.core import Frame, Target, extract
from framesift.export import export, manifest_frames
from framesift.raycast import TriangleScene


def rgb(mask):
    return np.where(mask[..., None], [12, 34, 56], [252, 219, 218]).astype(np.uint8)


def crop(mask, head=None):
    frame = Frame(0, "cam", "test", rgb(mask), [])
    return extract(frame, Target("other", mask, head))


class CropTests(unittest.TestCase):
    def test_strict_area_threshold(self):
        mask = np.zeros((192, 192), bool)
        mask[1:4, 1:4] = True
        self.assertIsNone(crop(mask))
        mask[130, 40] = True
        rgba, info = crop(mask)
        self.assertEqual(info["body"]["pixels"], 10)
        self.assertEqual(info["body"]["source"]["xywh"], [1, 1, 40, 130])
        self.assertEqual(rgba.shape, (128, 128, 4))
        self.assertEqual(info["head"]["state"], "unknown")

    def test_area_not_box_or_connected_component(self):
        mask = np.zeros((144, 144), bool)
        mask[22:25, 20:22] = True
        mask[100:102, 21:23] = True
        head = np.zeros_like(mask)
        head[22:24, 17:21] = True
        rgba, info = crop(mask, head)
        self.assertEqual(info["body"]["source"]["xywh"], [20, 22, 3, 80])
        self.assertEqual(info["head"]["source"]["xywh"], [20, 22, 1, 2])
        self.assertEqual(info["head"]["pixels"], 2)
        left, top, width, height = info["window_xywh"]
        self.assertEqual((width, height), (128, 128))
        self.assertTrue(0 <= left <= 16 and 0 <= top <= 16)
        self.assertEqual(info["head"]["crop"]["xywh"], [20 - left, 22 - top, 1, 2])
        self.assertEqual(info["head"]["source"]["center"], [20.5, 23.0])
        self.assertEqual(np.count_nonzero(rgba[:, :, 3]), 10)
        self.assertFalse(rgba[64 - top].any())
        mask[100, 21] = False
        self.assertIsNone(crop(mask, head))

    def test_clipped_at_frame_boundary(self):
        for x, y in [(0, 0), (0, 74), (188, 0), (188, 74)]:
            mask = np.zeros((80, 192), bool)
            mask[y:y+6, x:x+4] = True
            rgba, info = crop(mask, np.zeros_like(mask))
            self.assertEqual(info["head"]["state"], "hidden")
            self.assertIsNone(info["head"]["source"])
            left, top, width, height = info["window_xywh"]
            self.assertEqual((width, height), (128, 128))
            # The corner fixes horizontal placement. All 80 source rows
            # must fit between the unavoidable top and bottom padding.
            self.assertEqual(left, 0 if x == 0 else 64)
            self.assertTrue(-48 <= top <= 0)
            self.assertEqual(info["body"]["crop"]["xywh"], [x - left, y - top, 4, 6])
            np.testing.assert_array_equal(rgba[y - top, x - left], [12, 34, 56, 255])
            self.assertEqual(np.count_nonzero(rgba[..., 3]), 24)
            np.testing.assert_array_equal(rgba[rgba[..., 3] == 0], 0)

    def test_exact_fit_and_resize_no_background_bleeding(self):
        for side in (128, 129, 257, 1024, 2561):
            mask = np.zeros((side, 32), bool)
            mask[0, 4] = True
            mask[-8:, 14:24] = True
            head = np.zeros_like(mask)
            head[0, 4] = True
            rgba, info = crop(mask, head)
            alpha = rgba[..., 3] > 0
            self.assertTrue(alpha[0].any() and alpha[-1].any())
            self.assertTrue((rgba[alpha, :3] == [12, 34, 56]).all())
            self.assertFalse(rgba[~alpha].any())
            self.assertEqual(info["head"]["crop"]["xywh"][1:], [0, 1, 1])
            self.assertEqual(info["body"]["crop"]["xywh"][3], 128)
            self.assertEqual(info["body"]["pixels"], 81)
            self.assertAlmostEqual(info["scale"], 128 / side)

    def test_reject_non_boolean_or_misaligned_data(self):
        mask = np.ones((8, 8), bool)
        for wrong in (mask.astype("u1"), mask[:, 1:]):
            with self.assertRaises(ValueError):
                crop(mask, wrong)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        labels = np.zeros((250, 250), np.uint8)
        labels[5:15, 5:15] = 1
        labels[50:54, 45:50] = 2
        labels[20:30, 15:18] = 3
        labels[80:82, 120:123] = 3
        labels[60:63, 30:33] = 4
        self.labels = labels
        heads = np.zeros_like(labels)
        heads[20:22, 15:18] = 3
        for filename, data in [("labels", labels), ("head", heads), ("rgb", rgb(labels > 0))]:
            Image.fromarray(data).save(self.root / f"{filename}.png")
        self.path = self.root / "input.jsonl"
        self.row = {
            "pov": "a", "team": 1, "frame_id": 14, "sequence": "round1",
            "tick": 200.5, "labels": "labels.png", "heads": "head.png", "rgb": "rgb.png",
            "eye": [0, 0, 0],
            "players": [
                {"label": i, "player": chr(i + 96), "team": 1 if i == 1 else 2,
                 "groups": {"arm": [[0, 0, 2], [0, 100, 2]]}}
                for i in range(1, 5)
            ],
        }

    def _write(self, *rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_multiple_players_all_views_continuous_frames_and_point_checks(self):
        self._write(self.row, dict(self.row, frame_id=15), dict(self.row, pov="b", team=2))
        scene = TriangleScene([[[-1, -1, 1], [1, -1, 1], [0, 1, 1]]])
        result = export(manifest_frames(self.path), self.out, scene)
        self.assertEqual((result["views"], result["frames"], result["crops"]), (2, 3, 5))
        self.assertEqual(result["below_minimum"], 2)
        lines = (self.out / "annotations.jsonl").read_text().splitlines()
        rows = [json.loads(line) for line in lines]
        self.assertEqual([r["player"] for r in rows], ["b", "c", "b", "c", "a"])
        self.assertEqual(rows[1]["head"]["pixels"], 6)
        self.assertEqual(rows[1]["rays"]["groups"]["arm"]["clear"], [False, True])
        self.assertEqual(rows[1]["tick"], 200.5)
        for row in rows:
            x, y, w, h = row["window_xywh"]
            self.assertEqual((w, h), (128, 128))
            labels = self.labels[y:y+h, x:x+w]
            selected = labels == ord(row["player"]) - 96
            with Image.open(self.out / row["image"]) as im:
                self.assertEqual((im.size, im.mode), ((128, 128), "RGB"))
                np.testing.assert_array_equal(np.asarray(im), rgb(labels > 0))
            with Image.open(self.out / row["cutout"]) as im:
                self.assertEqual((im.size, im.mode), ((128, 128), "RGBA"))
                rgba = np.asarray(im)
                np.testing.assert_array_equal(rgba[..., 3], 255 * selected)
                np.testing.assert_array_equal(rgba[selected, :3], rgb(labels > 0)[selected])
                self.assertEqual(np.count_nonzero(rgba[..., 3]), row["body"]["pixels"])
        with self.assertRaises(FileExistsError):
            export(manifest_frames(self.path), self.out)

    def test_reject_duplicate_ids_and_unsafe_paths(self):
        for row in [dict(self.row, labels="../labels.png"),
                    dict(self.row, players=self.row["players"] * 2)]:
            self._write(row)
            with self.assertRaisesRegex(ValueError, "line 1"):
                list(manifest_frames(self.path))

    def test_incomplete_result_does_not_get_a_summary(self):
        self._write(self.row, self.row)
        with self.assertRaisesRegex(ValueError, "frame ID"):
            export(manifest_frames(self.path), self.out)
        self.assertFalse((self.out / "summary.json").exists())

    def test_no_enemy_in_frame_no_crop(self):
        self._write(dict(self.row, players=[self.row["players"][0]]))
        summary = export(manifest_frames(self.path), self.out)
        self.assertEqual(summary["crops"], 0)
        self.assertFalse((self.out / "images").exists())
