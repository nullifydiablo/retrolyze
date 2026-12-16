"""Local synthetic AWMH map fixtures. These tests never access the network."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

from framesift.raycast import AwpyScene, analyze_frame
from framesift.winrays import DEFAULT_VERSION, obscured_by_smoke, player_groups, resolve_mesh


# One square at x=1, with y,z in [-1,1]. Fixture only, not game data.
WALL = (struct.pack("<4sIII", b"AWMH", 1, 4, 2)
        + np.array([[1, -1, -1], [1, 1, -1], [1, 1, 1], [1, -1, 1]], "<f4").tobytes()
        + np.array([0, 1, 2, 0, 2, 3], "<u4").tobytes())


def _archive():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        package.writestr("de_mirage.mesh", WALL)
        package.writestr("de_test.mesh", WALL)
        package.writestr("../unwanted.txt", b"ignored")
    return data.getvalue()


class TestMapResolution(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cache = Path(scratch.name)
        self.path = self.cache / str(DEFAULT_VERSION) / "geometry" / "de_mirage.mesh"
        guard = patch("framesift.winrays.urlopen", side_effect=AssertionError("Unexpected network request"))
        self.network = guard.start()
        self.addCleanup(guard.stop)

    def test_local_only_and_match_version(self):
        with patch.dict(os.environ, {"AWPY_DATA_DIR": str(self.cache)}):
            self.assertIsNone(resolve_mesh("de_mirage"))
            self.assertFalse(self.path.parent.exists())
            self.path.parent.mkdir(parents=True)
            self.path.write_bytes(WALL)
            self.assertEqual(resolve_mesh("de_mirage", version=str(DEFAULT_VERSION)), self.path)
            self.assertEqual(resolve_mesh("de_mirage", mesh=self.path), self.path)
            self.assertIsNone(resolve_mesh("de_mirage", version=DEFAULT_VERSION - 1))
            self.assertIsNone(resolve_mesh("de_other"))
            with self.assertRaisesRegex(ValueError, "ClientVersion"):
                resolve_mesh("de_mirage", mesh=self.path, version=DEFAULT_VERSION - 1)
            with self.assertRaises(ValueError):
                resolve_mesh("de_wrong", mesh=self.path)
            with self.assertRaisesRegex(ValueError, "verified download"):
                resolve_mesh("de_mirage", version=DEFAULT_VERSION + 1, allow_download=True)
        self.network.assert_not_called()

    def test_reject_bad_names_versions_and_truncated_files(self):
        for name in ("../de_mirage", "N:/map", "demo.mesh", None, "de_x\n", "NUL", "con", "Com1"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                resolve_mesh(name, cache_dir=self.cache, allow_download=True)
        for version in (-27, "", "../1", None, False):
            with self.subTest(version=version), self.assertRaises(ValueError):
                resolve_mesh("de_mirage", cache_dir=self.cache, version=version, allow_download=True)
        self.path.parent.mkdir(parents=True)
        for content in (b"bad", WALL[:-1], b"FAIL" + WALL[4:]):
            self.path.write_bytes(content)
            with self.assertRaises(ValueError):
                resolve_mesh("de_mirage", cache_dir=self.cache, allow_download=True)
        self.network.assert_not_called()

    def test_explicit_fetch_uses_only_expected_member_and_reuses_verified_archive(self):
        archive = _archive()
        expected = (len(archive), hashlib.sha256(archive).hexdigest())
        self.network.side_effect = None
        self.network.return_value = io.BytesIO(archive)
        with patch.dict("framesift.winrays._ARCHIVES", {DEFAULT_VERSION: expected}):
            self.assertEqual(resolve_mesh("de_mirage", cache_dir=self.cache, allow_download=True), self.path)
            self.assertEqual(self.path.read_bytes(), WALL)
            self.assertFalse((self.path.parent / "de_test.mesh").exists())
            self.assertEqual(resolve_mesh("de_test", cache_dir=self.cache).read_bytes(), WALL)
            self.assertIsNone(resolve_mesh("de_absent", cache_dir=self.cache))
        self.assertEqual(list(self.cache.rglob("unwanted.txt")), [])
        self.network.assert_called_once()
        self.assertTrue(self.network.call_args.args[0].endswith(f"/{DEFAULT_VERSION}/geometry.zip"))

    def test_bad_digest_never_publishes_a_file(self):
        archive = _archive()
        self.network.side_effect = None
        self.network.return_value = io.BytesIO(archive)
        with patch.dict("framesift.winrays._ARCHIVES", {DEFAULT_VERSION: (len(archive), "0" * 64)}):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                resolve_mesh("de_mirage", cache_dir=self.cache, allow_download=True)
        self.assertFalse(self.path.exists())
        self.assertFalse((self.path.parent.parent / "geometry.zip").exists())

    @unittest.skipUnless(importlib.util.find_spec("awpy"), "optional Awpy is unavailable")
    def test_local_geometry_with_awpy(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(WALL)
        scene = AwpyScene(resolve_mesh("de_mirage", cache_dir=self.cache))
        groups = player_groups({"eye": [2, 0, 0.25], "origin": [2, 0, -0.4],
                                "attachments": {"a": [2, 4, 0]}})
        result = analyze_frame({"eye": [0, 0, 0], "groups": groups}, scene)
        self.assertFalse(result["groups"]["eye"]["any_visible"])
        self.assertFalse(result["groups"]["origin"]["any_visible"])
        self.assertTrue(result["groups"]["a"]["any_visible"])


class TestRecordedSamples(unittest.TestCase):
    def test_uses_only_supplied_positions(self):
        self.assertEqual(player_groups({}), {})
        groups = player_groups({"eye": [1, 2, 3], "origin": None, "attachments": {
            "A": [3, 2, 1], "B": {"position": {"x": 2, "y": 3, "z": 4}}, "missing": None}})
        self.assertEqual(groups, {"eye": [[1, 2, 3]], "A": [[3, 2, 1]], "B": [[2, 3, 4]]})
        with self.assertRaises(ValueError):
            player_groups({"eye": [0, 0, np.nan]})
        with self.assertRaises(ValueError):
            player_groups({"attachments": {"origin": [1, 2, 3]}})

    def test_smoke_uses_finite_segments_and_all_points(self):
        eye = [0, 0, 0]
        groups = {"A": [[10, 0, 0], [0, 10, 0]]}
        self.assertFalse(obscured_by_smoke(eye, groups, []))
        self.assertFalse(obscured_by_smoke(eye, groups, [[12, 0, 0, 1], [-1.5, 0, 0, 1]]))
        self.assertTrue(obscured_by_smoke(eye, groups, [[2, 5, 0, 2]]))
        self.assertTrue(obscured_by_smoke(eye, groups, [[13, 0, 0, 1], [0, 0, 0, 1]]))
        self.assertTrue(obscured_by_smoke(eye, {"A": [eye]}, [[0, 0, 0, 1]]))
        self.assertFalse(obscured_by_smoke(eye, {"A": []}, [[0, 0, 0, 1]]))
        for smoke in ([0, 0, 0], [0, 0, 0, -1], [0, 0, np.inf, 1]):
            with self.assertRaises(ValueError):
                obscured_by_smoke(eye, groups, [smoke])


if __name__ == "__main__":
    unittest.main()
