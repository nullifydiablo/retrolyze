"""Offline geometry and stream tests. No game or downloaded maps required."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from framesift.raycast import AwpyScene, TriangleScene, analyze_frame, main, process_stream


# Square at x=1. The shared diagonal goes through the centre.
WALL = [[[1, -1, -1], [1, 1, -1], [1, 1, 1]],
        [[1, -1, -1], [1, 1, 1], [1, -1, 1]]]
FRAME = {"frame_id": "cam/42", "eye": [0, 0, 0],
         "groups": {"part": [[2, 0, 0], [2, 3, 0]], "left hand": [[0.5, 0, 0]]}}


def check(scene, points, **kwargs):
    frame = {"eye": [0, 0, 0], "groups": {"samples": points}}
    return analyze_frame(frame, scene, **kwargs)["groups"]["samples"]["clear"]


class TestGeometry(unittest.TestCase):
    def test_partial_occlusion_and_order(self):
        scene = TriangleScene(WALL)
        result = analyze_frame(FRAME, scene)
        self.assertEqual(result["frame_id"], "cam/42")
        self.assertFalse(result["fov_applied"])
        self.assertTrue(result["any_visible"])
        self.assertEqual(result["groups"]["part"], {
            "clear": [False, True], "in_view": None, "visible": [False, True],
            "any_visible": True, "point_count": 2, "visible_count": 1})
        self.assertEqual(result["groups"]["left hand"]["visible"], [True])
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_shared_seam_edge_vertex_and_reversed_winding(self):
        points = [[2, 0, 0], [2, -2, 0], [2, -2, -2], [2, 2.001, 0],
                  [2, 0, 1], [2, 1, 0], [0.9, 0, 0], [-2, 0, 0]]
        for triangles in (WALL, np.array(WALL)[:, ::-1]):
            self.assertEqual(check(TriangleScene(triangles), points),
                             [False, False, False, True, False, False, True, True])

    def test_degenerate_parallel_and_coplanar(self):
        self.assertEqual(check(TriangleScene([[[1, 0, 0]] * 3]), [[2, 0, 0]]), [True])
        self.assertEqual(check(TriangleScene(WALL), [[0, 0, 1]]), [True])
        flat = [[[0, -1, 0], [2, 1, 0], [2, -1, 0]]]
        self.assertEqual(check(TriangleScene(flat), [[3, 0, 0]]), [True])

    def test_endpoint_margin_is_a_distance(self):
        scene = TriangleScene(WALL)
        self.assertEqual(check(scene, [[1, 0, 0], [1.0005, 0, 0], [1.002, 0, 0]]),
                         [True, True, False])
        self.assertEqual(check(scene, [[1.0005, 0, 0]], endpoint_epsilon=0.0), [False])
        near = {"eye": [0.9995, 0, 0], "groups": {"p": [[50, 0, 0]]}}
        self.assertTrue(analyze_frame(near, scene)["any_visible"])
        near["eye"][0] = 0.998
        self.assertFalse(analyze_frame(near, scene)["any_visible"])

    def test_zero_length_and_empty_groups(self):
        scene = Mock()
        frame = {"eye": [0, 0, 0], "groups": {"missing": [], "same": [[0, 0, 0]]}}
        groups = analyze_frame(frame, scene)["groups"]
        self.assertEqual(groups["same"]["clear"], [True])
        self.assertEqual(groups["missing"]["point_count"], 0)
        self.assertFalse(groups["missing"]["any_visible"])
        self.assertFalse(analyze_frame(dict(frame, groups={}), scene)["any_visible"])
        scene.is_visible_many.assert_not_called()

    def test_clip_bounds_depth_and_negative_w(self):
        points = [[-1, 1, 0], [1, 1, 1], [0, 0, 0.5], [1.01, 0, 1], [0, 1.1, 0],
                  [0, 0, -0.01], [0, 0, 1.01]]
        frame = {"eye": [0, 0, 0], "groups": {"p": points}, "clip_from_world": np.eye(4)}
        group = analyze_frame(frame, TriangleScene([]))["groups"]["p"]
        self.assertEqual(group["in_view"], [True] * 3 + [False] * 4)
        self.assertEqual(group["visible"], group["in_view"])
        self.assertEqual(group["clear"], [True] * len(points))
        # A row-major projection with w=x separates points in front from behind.
        frame["clip_from_world"] = [[0, 1, 0, 0], [0, 0, 1, 0],
                                    [0.5, 0, 0, 0], [1, 0, 0, 0]]
        frame["groups"] = {"p": [[2, 0, 0], [0, 0, 0], [-1, 0, 0], [4, 5, 0]]}
        result = analyze_frame(frame, TriangleScene(WALL))
        self.assertTrue(result["fov_applied"])
        self.assertEqual(result["groups"]["p"]["in_view"], [True, False, False, False])
        self.assertFalse(result["any_visible"])

    def test_random_segments_against_analytic_plane_intersection(self):
        rng = np.random.default_rng(41)
        points = rng.uniform(-4.0, 4.0, (500, 3))
        # At x=1, the segment hits (1, y/x, z/x) exactly when x>1.
        blocked = (points[:, 0] > 1) & (np.abs(points[:, 1:]).max(axis=1) <= points[:, 0])
        self.assertEqual(check(TriangleScene(WALL), points, endpoint_epsilon=0), (~blocked).tolist())

    def test_reject_malformed_geometry(self):
        for changes in ({"eye": [1, 2]}, {"eye": [1, 2, np.nan]}, {"groups": {"p": [1, 2, 3]}},
                        {"groups": {"p": [[0, np.inf, 0]]}}, {"groups": []}, {"clip_from_world": [[0]]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze_frame(dict(FRAME, **changes), TriangleScene([]))
        for margin in (np.nan, np.inf, -1):
            with self.assertRaises(ValueError):
                analyze_frame(FRAME, TriangleScene([]), endpoint_epsilon=margin)
        with self.assertRaises(ValueError):
            TriangleScene([[0, 0, 0]])


class TestAwpy(unittest.TestCase):
    def test_cached_map_selection_and_legacy_checker(self):
        checker = SimpleNamespace(is_visible=lambda a, b: b[1] > 1)
        factory = Mock(return_value=checker)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AWPY_DATA_DIR": tmp}), \
                patch.dict(sys.modules, {"awpy": SimpleNamespace(VisibilityChecker=factory)}):
            paths = [Path(tmp, str(version), "geometry", "de_test.mesh") for version in (9, 10)]
            for path in paths:
                path.parent.mkdir(parents=True)
                path.touch()
            scene = AwpyScene("de_test")
            factory.assert_called_once_with(paths[1])
            self.assertEqual(check(scene, FRAME["groups"]["part"]), [False, True])
            self.assertEqual(AwpyScene("de_test", version=9).path, paths[0])
            with self.assertRaises(FileNotFoundError):
                AwpyScene("de_test", version=11)
            self.assertEqual(factory.call_count, 2)

    def test_batch_checker_receives_trimmed_segments(self):
        checker = Mock()
        checker.is_visible_many.return_value = [False, True, True]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(sys.modules, {"awpy": SimpleNamespace(VisibilityChecker=lambda p: checker)}):
            path = Path(tmp, "map.mesh")
            path.touch()
            result = analyze_frame(FRAME, AwpyScene(path))
            self.assertEqual(result["groups"]["part"]["clear"], [False, True])
            checker.is_visible_many.assert_called_once()
            starts, ends = checker.is_visible_many.call_args.args
            np.testing.assert_allclose(starts[0], [0.001, 0, 0])
            np.testing.assert_allclose(ends[0], [1.999, 0, 0])

    @unittest.skipUnless(importlib.util.find_spec("awpy"), "optional Awpy is not installed")
    def test_local_awpy_mesh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "wall.mesh")
            path.write_bytes(struct.pack("<4sIII", b"AWMH", 1, 6, 2)
                             + np.asarray(WALL, dtype="<f4").tobytes()
                             + np.arange(6, dtype="<u4").tobytes())
            points = [[2, 0, 0.25], [2, 3, 0], [0.5, 0, 0]]
            self.assertEqual(check(AwpyScene(path), points), [False, True, True])


class TestStream(unittest.TestCase):
    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            mesh, frames, output = (Path(tmp, name) for name in ("m.json", "f.jsonl", "out.jsonl"))
            mesh.write_text(json.dumps(WALL), encoding="utf-8")
            frames.write_text(json.dumps(FRAME) + "\n\n" + json.dumps(dict(FRAME, frame_id=17)),
                              encoding="utf-8-sig")
            args = ["--triangles", str(mesh), "--input", str(frames), "--output", str(output)]
            self.assertEqual(main(args), 0)
            results = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["frame_id"] for row in results], ["cam/42", 17])
            self.assertEqual(results[0], analyze_frame(FRAME, TriangleScene(WALL)))
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(args)

    def test_error_includes_input_line(self):
        with self.assertRaisesRegex(ValueError, "line 2"):
            process_stream(io.StringIO("\n{}"), io.StringIO(), TriangleScene([]))


if __name__ == "__main__":
    unittest.main()
