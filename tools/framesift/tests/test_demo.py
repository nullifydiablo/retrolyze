"""Exercise the local demo adapter without Docker, CS2 or the rendering dependencies."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from framesift import demo


class DemoRunnerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.argv = [
            "--demo", str(self.root / "two words.dem"),
            "--renderer", str(self.root / "local checkout"),
            "--work", str(self.root / "work"),
            "--out", str(self.root / "results"),
        ]
        self.args = demo.parse_args(self.argv)

    def test_plan_is_side_effect_free(self):
        output = StringIO()
        with patch.object(demo.subprocess, "run") as run, redirect_stdout(output):
            self.assertEqual(0, demo.main(self.argv))
        run.assert_not_called()
        self.assertIn("Plan only", output.getvalue())
        self.assertIn("64 fps", output.getvalue())
        self.assertIn("depth on", output.getvalue())
        self.assertFalse(any(self.root.iterdir()))

    def test_windows_diagnostic(self):
        errors = StringIO()
        with patch.object(sys, "platform", "win32"), redirect_stderr(errors), patch.object(
            demo.subprocess, "run"
        ) as run:
            self.assertEqual(1, demo.main([*self.argv, "--run"]))
        self.assertIn("Linux x86-64", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())
        run.assert_not_called()

    def test_no_remote_inputs_or_invalid_settings(self):
        for option in (["--demo", "s3://bucket/file.dem"], ["--demo", "demo.zip"],
                       ["--out", str(self.args.work)], ["--containers", "0"], ["--fps", "60"]):
            with self.subTest(option=option), self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                demo.parse_args([*self.argv, *option])

    def test_dispatch_uses_renderer_env_and_keeps_paths_intact(self):
        with patch.object(demo.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(7, demo._dispatch(self.args))
        command, = run.call_args.args
        self.assertEqual(command[0], str(self.args.renderer / ".venv/bin/python"))
        self.assertIn(str(self.args.demo), command)
        self.assertIn("--rays", command)
        self.assertIn("--depth", command)
        self.assertEqual(self.args.renderer, run.call_args.kwargs["cwd"])
        self.assertIn(str(self.args.renderer / "src/CounterStrike"), run.call_args.kwargs["env"]["PYTHONPATH"])
        self.assertFalse(run.call_args.kwargs.get("shell"))
        for unsupported in ("upload", "all", "aws", "install"):
            self.assertNotIn(unsupported, command)
        with patch.object(demo.subprocess, "run") as run:
            demo._dispatch(demo.parse_args([*self.argv, "--no-depth", "--no-rays"]))
            self.assertIn("--no-depth", run.call_args.args[0])
            self.assertIn("--no-rays", run.call_args.args[0])

    def test_scratch_must_be_empty_or_compatible(self):
        self.args.demo.write_bytes(b"PBDEMS2\0")
        self.args.work.mkdir()
        existing = self.args.work / "other.txt"
        existing.write_text("existing")
        with self.assertRaisesRegex(ValueError, "empty"):
            demo._start_run(self.args, {}, {})
        self.assertEqual(existing.read_text(), "existing")
        self.args.work = self.root / "separate"
        first = demo._start_run(self.args, {}, {"fps": 64})
        self.assertEqual(first, demo._start_run(self.args, {}, {"fps": 64}))
        with self.assertRaisesRegex(ValueError, "changed"):
            demo._start_run(self.args, {}, {"fps": 32})
        self.args.demo.write_bytes(b"PBDEMS2\0another")
        with self.assertRaisesRegex(ValueError, "changed"):
            demo._start_run(self.args, {}, {"fps": 64})

    def test_read_only_linux_build_preflight(self):
        source = self.args.renderer / "src/CounterStrike/renderer/capture/poses.cpp"
        source.parent.mkdir(parents=True)
        client = self.root / "bin/linuxsteamrt64/libclient.so"
        client.parent.mkdir(parents=True)
        client.touch()
        source.write_text('{"' + "a" * 40 + '", placeholder},')
        with patch.object(demo.subprocess, "run") as run:
            run.return_value.stdout = "Build ID: " + "a" * 40
            demo._check_client_build(self.root, self.args.renderer)
            self.assertEqual(run.call_args.args[0], ["readelf", "--notes", str(client)])
            run.return_value.stdout = "Build ID: " + "b" * 40
            with self.assertRaisesRegex(ValueError, "Unsupported Linux"):
                demo._check_client_build(self.root, self.args.renderer)
            run.return_value.stdout = ""
            with self.assertRaisesRegex(ValueError, "Unable to verify"):
                demo._check_client_build(self.root, self.args.renderer)

    def test_coverage_distinguishes_missing_rounds_and_incomplete_rosters(self):
        rows = [SimpleNamespace(round_idx=number, pov_idx=pov)
                for number, count in [(0, 10), (2, 9)] for pov in reversed(range(count))]
        coverage = demo._coverage(4, {0, 2, 3}, rows)
        self.assertEqual(coverage[0]["pov_indices"], list(range(10)))
        self.assertFalse(coverage[1]["has_playable_interval"])
        self.assertEqual(coverage[2]["pov_indices"], list(range(9)))
        self.assertTrue(coverage[3]["has_playable_interval"])
        self.assertEqual(coverage[3]["pov_indices"], [])

    def test_all_clips_rendered_and_incomplete_capture_rejected(self):
        self.args.work.mkdir()
        root = self.args.work / "dataset/clips"
        match = root / "map=de_cache/match=abc"
        clips, rendered = [], []
        for r in range(2):
            for pov in range(10):
                path = match / f"round={r:03d}/pov={pov:02d}"
                path.mkdir(parents=True)
                for filename in ("rgb.mp4", "cameras.parquet", "poses.parquet"):
                    (path / filename).touch()
                clip = SimpleNamespace(clip_path=path.relative_to(root), start_tick=600, end_tick=664,
                                       to_dict=lambda: dict(frames=64))
                clips.append(clip)
                rendered.append((path, dict(status="complete", fps=64, frames=64)))
        renderer = Mock()
        renderer.get_player_clips.return_value = clips
        renderer.render_clips.return_value = rendered
        module = SimpleNamespace(CS2DemoRenderer=lambda config: renderer)
        with patch.dict(sys.modules, {"renderer.render": module}):
            report = dict(planned_views=20)
            demo._render(self.args, match, {}, report)
            renderer.render_clips.assert_called_once_with(clips, root)
            self.assertEqual(report["captured_frames"], 1280)
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                demo._render(self.args, match, {"capture_depth": True}, report)
            for path, item in rendered:
                (path / "depth.mkv").touch()
            demo._render(self.args, match, {"capture_depth": True}, report)
            rendered[-1][1]["frames"] = 63
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                demo._render(self.args, match, {}, report)
            rendered.pop()
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                demo._render(self.args, match, {}, report)

    def test_local_asset_paths_and_capture_command(self):
        self.args.work.mkdir()
        match = self.args.work / "dataset/clips/map=de_cache/match=abc"
        build = dict(client_version=100, patch_version="test")
        exporter = self.root / "exporter.dll"

        def fake_export(_match, _game, dest, *, config, maps, exporter):
            self.assertEqual(maps, ["de_cache"])
            self.assertEqual(json.loads(config.read_text())["map_geometry"], str(self.args.work / "map-geometry"))
            (dest / "maps").mkdir(parents=True)
            (dest / "maps/de_cache.mesh").touch()
            (dest / "models.json").touch()
            (dest / "assets.json").write_text(json.dumps(dict(game_build=build)))

        geometry = Mock()
        with patch.dict(sys.modules, {
            "dataset.annotations.assets.export": SimpleNamespace(DEFAULT_EXPORTER=exporter, export_assets=fake_export),
            "dataset.annotations.assets.map_geometry": SimpleNamespace(generate_map_geometry=geometry),
        }):
            assets, mesh = demo._assets(self.args, self.root, build, match, {"map": "de_cache"})
            geometry.assert_called_once_with(self.root, self.args.work / "map-geometry", ["de_cache"])
        self.assertEqual(assets, self.args.work / "dataset/annotations/map=de_cache/match=abc/assets")
        self.assertEqual(mesh, assets / "maps/de_cache.mesh")
        command = demo._capture_command(self.args, match, assets, mesh)
        self.assertEqual(command[3:], ["framesift", "capture", str(match), "--assets", str(assets),
                                      "--mesh", str(mesh), "--out", str(self.args.out), "--rays"])
        args = demo.parse_args([*self.argv, "--no-rays"])
        self.assertNotIn("--rays", demo._capture_command(args, match, assets, mesh))


if __name__ == "__main__":
    unittest.main()
