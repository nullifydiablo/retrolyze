"""Regression checks for random, scene-preserving player placement."""
import itertools
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call

import numpy as np
from PIL import Image

from framesift.core import Frame, Target, context_crop, extract
from framesift.export import export


def scene():
    y, x = np.indices((352, 408))
    rgb = np.stack([x % 251, y % 229, (x + y) % 255], axis=-1).astype(np.uint8)
    mask = np.zeros(x.shape, bool)
    mask[165:167, 170:175] = True
    mask[208:211, 196:199] = True
    head = np.zeros_like(mask)
    head[165, 170:173] = True
    return Frame(0, "a", "round", rgb, [Target("b", mask, head)])


class PlacementTests(unittest.TestCase):
    def test_all_four_extreme_placements_preserve_disconnected_pixels(self):
        frame = scene()
        player = frame.targets[0]
        for x, y in itertools.product((0, 128-29), (0, 128-46)):
            rng = Mock()
            rng.randint.side_effect = [170-x, 165-y]
            rgba, row = extract(frame, player, rng=rng)
            self.assertEqual(rng.randint.call_args_list, [call(199-128, 170), call(211-128, 165)])
            self.assertEqual(row["body"]["crop"]["xywh"], [x, y, 29, 46])
            self.assertEqual(row["head"]["crop"]["xywh"], [x, y, 3, 1])
            self.assertEqual(row["head"]["crop"]["center"], [x+1.5, y+.5])
            self.assertEqual(np.count_nonzero(rgba[..., 3]), 19)
            self.assertTrue(rgba[y, x, 3] and rgba[y+45, x+28, 3])

    def test_frame_edge_restricts_range_without_clamping_random_draws(self):
        frame = scene()
        mask = np.zeros(frame.rgb.shape[:2], bool)
        mask[327:350, 5:18] = True
        rng = Mock()
        rng.randint.side_effect = [5, 224]
        _, row = extract(frame, Target("b", mask), rng=rng)
        self.assertEqual(rng.randint.call_args_list, [call(0, 5), call(222, 224)])
        self.assertEqual(row["window_xywh"], [5, 224, 128, 128])
        np.testing.assert_array_equal(context_crop(frame.rgb, row["window_xywh"]), frame.rgb[224:, 5:133])

    def test_random_draws_for_each_frame_and_subject(self):
        frame = scene()
        mask = np.roll(frame.targets[0].visible, 70, axis=1)
        frame.targets.append(Target("c", mask))
        second = Frame(1, frame.pov, frame.sequence, frame.rgb, frame.targets)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            rng = random.Random(39)
            export([frame, second], root, rng=rng)
            rows = [json.loads(line) for line in (root / "annotations.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), 4)
            self.assertEqual(len({tuple(r["body"]["crop"]["xywh"]) for r in rows}), 4)
            for row in rows:
                x, y, w, h = row["window_xywh"]
                with Image.open(root / row["image"]) as image, Image.open(root / row["cutout"]) as cutout:
                    np.testing.assert_array_equal(np.array(image), frame.rgb[y:y+h, x:x+w])
                    alpha = np.array(cutout)[..., 3] > 0
                    np.testing.assert_array_equal(np.array(image)[alpha], np.array(cutout)[alpha, :3])

    def test_large_subject_uses_same_pixel_groups_for_rgb_and_labels(self):
        frame = scene()
        mask = np.zeros(frame.rgb.shape[:2], bool)
        mask[21, 85] = True
        mask[268:278, 121:145] = True
        head = np.zeros_like(mask)
        head[21, 85] = True
        rgba, row = extract(frame, Target("b", mask, head), rng=random.Random(91))
        left, top, side, _ = row["window_xywh"]
        self.assertEqual((top, side), (21, 257))
        self.assertEqual(row["body"]["crop"]["xywh"][3], 128)
        crop = context_crop(frame.rgb, row["window_xywh"])
        # Independent reference using the source pixel centres in the reduced grid.
        v, u = np.indices((side, side))
        dest = (np.floor((v+.5)*128/side)*128 + np.floor((u+.5)*128/side)).astype(int).ravel()
        colors = frame.rgb[top:top+side, left:left+side].reshape(-1, 3)
        expected = np.stack([np.bincount(dest, c)/np.bincount(dest) for c in colors.T], axis=-1)
        np.testing.assert_array_equal(crop, np.rint(expected).astype(np.uint8).reshape(128, 128, 3))
        expected_alpha = np.bincount(dest, mask[top:top+side, left:left+side].ravel()) > 0
        np.testing.assert_array_equal(rgba[:, :, 3] > 0, expected_alpha.reshape(128, 128))
        self.assertEqual(row["head"]["crop"]["xywh"], [int((85-left+.5)*128/257), 0, 1, 1])

    def test_square_exact_fit_is_fixed_and_tiny_frame_keeps_every_pixel(self):
        frame = scene()
        mask = np.zeros(frame.rgb.shape[:2], bool)
        mask[35:163, 218:346] = True
        _, row = extract(frame, Target("b", mask), rng=random.Random(46))
        self.assertEqual(row["window_xywh"], [218, 35, 128, 128])
        rgb = frame.rgb[:80, :64]
        target = Target("b", np.ones((80, 64), bool))
        rgba, row = extract(Frame(0, "a", "s", rgb, [target]), target, rng=random.Random(17))
        crop = context_crop(rgb, row["window_xywh"])
        np.testing.assert_array_equal(crop[rgba[..., 3] > 0], rgb.reshape(-1, 3))
        np.testing.assert_array_equal(crop[rgba[..., 3] == 0], 114)


if __name__ == "__main__":
    unittest.main()
