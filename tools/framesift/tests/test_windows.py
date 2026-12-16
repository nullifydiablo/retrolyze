"""Exercise the Windows runner with a synthetic recorder and no game process."""

import json
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

try:
    import numpy as np
    from framesift import windows
    from framesift.core import Frame, Target
    from framesift.winplan import Clip
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "PIL"}:
        raise
    windows = None


@unittest.skipIf(windows is None, "Requires NumPy and Pillow")
class WindowsRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.out = self.root / "result"
        self.demo = self.root / "sample.dem"
        self.game = self.root / "game/bin/win64/cs2.exe"
        self.clips = [Clip(0, 0, 1, "100", "CT", 10, 11),
                      Clip(0, 1, 2, "101", "T", 10, 11)]
        self.jobs = windows.jobs_for(self.clips)
        self.log = Mock()
        self.enterContext(patch.object(windows, "sys", platform="win32"))
        self.tasks = self.enterContext(patch.object(windows, "subprocess"))
        self.tasks.check_output.return_value = b'"Steam.exe","100"'
        self.enterContext(patch.object(windows, "demo_info", return_value={"map_name": "de_test"}))
        self.enterContext(patch.object(windows, "plan_demo", return_value=self.clips))
        self.enterContext(patch.object(windows, "plan_smokes", return_value=[]))
        self.find = self.enterContext(patch.object(windows, "find_game", return_value=self.game))
        self.mesh = self.enterContext(patch.object(windows, "resolve_mesh"))
        self.record = self.enterContext(patch.object(windows, "_record"))

    def test_plan_is_read_only_without_steam_or_mesh(self):
        self.clips.extend([Clip(1, 0, 1, "100", "T", 50, 52),
                           Clip(1, 1, 2, "101", "CT", 50, 80),
                           Clip(1, 2, 3, "102", "CT", 50, 51)])
        report = windows.run(self.demo, None, mode="plan", log=self.log, rays=True)
        self.assertEqual((report["map"], report["players"], report["rounds"]),
                         ("de_test", 3, 2))
        self.assertEqual((report["views"], report["frames"]), (5, 35))
        self.assertEqual(windows.jobs_for(self.clips)[3].enemies, (self.clips[2],))
        self.assertEqual(list(self.root.iterdir()), [])
        self.find.assert_not_called()
        self.tasks.check_output.assert_not_called()
        self.record.assert_not_called()
        self.mesh.assert_not_called()

    def test_local_drive_path_validation(self):
        path = Mock()
        path.resolve.return_value = PureWindowsPath(r"D:\Local demos\match.dem")
        self.assertEqual(windows._safe(path), "D:/Local demos/match.dem")
        for value in (r"\\host\folder\demo.dem", 'C:/a"b.dem', "C:/a;b.dem",
                      "C:/a{b}.dem", "C:/a\nb.dem", "relative.dem"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                path.resolve.return_value = PureWindowsPath(value)
                windows._safe(path)

    def test_reject_existing_output_and_incompatible_process_state(self):
        with self.assertRaises(FileExistsError):
            windows.run(self.demo, self.root, mode="full", log=self.log)
        for tasks in (b"", b'"Steam.exe","42"\n"CS2.EXE","12"'):
            self.tasks.check_output.return_value = tasks
            with self.subTest(tasks=tasks), self.assertRaisesRegex(RuntimeError, "Steam"):
                windows.run(self.demo, self.out, mode="full", log=self.log)
        self.assertFalse(self.out.exists())
        self.record.assert_not_called()

    def test_missing_geometry_stops_before_recording(self):
        settings = self.game.parents[2] / "csgo/steam.inf"
        settings.parent.mkdir(parents=True)
        settings.write_text("ClientVersion=123456\n", encoding="utf8")
        self.mesh.return_value = None
        with self.assertRaisesRegex(FileNotFoundError, "geometry"):
            windows.run(self.demo, self.out, mode="full", rays=True, cache=self.root, log=self.log)
        self.mesh.assert_called_once_with("de_test", version=123456, mesh=None,
                                         cache_dir=self.root, allow_download=True)
        self.record.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_quick_test_records_only_selected_job_and_reports_failure(self):
        self.record.side_effect = RuntimeError("Recording failed")
        with patch.object(windows, "test_job", return_value=self.jobs[1]) as select:
            with self.assertRaisesRegex(RuntimeError, "Recording failed"):
                windows.run(self.demo, self.out, mode="test", log=self.log)
        select.assert_called_once_with(self.demo, self.jobs)
        self.assertEqual(self.record.call_args.args[2], [self.jobs[1]])
        self.assertFalse((self.out / "summary.json").exists())

    def test_full_export_combines_views_and_resolves_image_paths(self):
        ws = Mock()
        messages = [{"type": "status", "message": "Connected"}]
        for i, job in enumerate(self.jobs):
            take = self.root / job.key / "take"
            (take / "rgb").mkdir(parents=True)
            (take / "rgb/video.mkv").touch()
            messages.extend([{"type": "start", "job": i, "takeFolder": str(take)},
                             {"type": "frame", "job": i, "index": 0, "tick": job.start},
                             {"type": "end", "job": i, "frames": 1}])
        messages.append({"type": "done"})
        ws.recv.side_effect = map(json.dumps, messages)

        def record(demo, out, jobs, smokes, game, hlae, scene, report, keep, cancelled, log):
            windows._process(ws, jobs, self.root, out, smokes, scene, report, keep, cancelled, log)

        def frames(take, job, metadata, smokes, cancelled):
            self.assertEqual(take, self.root / job.key / "take")
            self.assertEqual(len(metadata), 1)
            yield Frame(0, job.viewer.steamid, job.key, np.zeros((24, 24, 3), np.uint8),
                        [Target(job.enemies[0].steamid, np.ones((24, 24), bool))],
                        tick=metadata[0]["tick"])

        self.record.side_effect = record
        with patch.object(windows, "frames", frames):
            report = windows.run(self.demo, self.out, mode="full", log=self.log)
        self.assertTrue(report["complete"])
        self.assertEqual((report["views"], report["frames"], report["crops"]), (2, 2, 2))
        self.assertEqual(set(report["clips"]), {j.key for j in self.jobs})
        self.assertEqual(json.loads((self.out / "summary.json").read_text(encoding="utf8")), report)
        rows = [json.loads(s) for s in
                (self.out / "annotations.jsonl").read_text(encoding="utf8").splitlines()]
        self.assertEqual([(r["pov"], r["player"]) for r in rows], [("100", "101"), ("101", "100")])
        for row, job in zip(rows, self.jobs):
            self.assertNotEqual(row["image"], row["cutout"])
            for field in ("image", "cutout"):
                self.assertTrue(row[field].startswith(f"clips/{job.key}/"))
                self.assertTrue((self.out / row[field]).is_file())
            self.assertFalse((self.root / job.key / "take/rgb/video.mkv").exists())
        self.assertEqual(ws.send.call_args_list, [call("next"), call("next")])
        self.log.assert_any_call("Connected")
        self.mesh.assert_not_called()

    def test_reject_bad_recorder_messages_before_decoding(self):
        start = {"type": "start", "job": 0, "takeFolder": str(self.root / self.jobs[0].key / "take")}
        cases = [
            ([dict(start, takeFolder=str(self.root / "other"))], ValueError, "outside"),
            ([dict(start, job=1)], ValueError, "Unexpected"),
            ([start, {"type": "frame", "job": 0, "index": 1}], ValueError, "Out-of-order"),
            ([start, {"type": "end", "job": 0, "frames": 1}], ValueError, "Out-of-order"),
            ([{"type": "error", "message": "No camera"}], RuntimeError, "No camera"),
            ([], InterruptedError, "Stopped"),
        ]
        for n, (messages, exception, reason) in enumerate(cases):
            out = self.root / str(n)
            out.mkdir()
            ws, cancelled = Mock(), Event()
            ws.recv.side_effect = map(json.dumps, messages)
            if not messages:
                cancelled.set()
            with self.subTest(messages=messages), self.assertRaisesRegex(exception, reason):
                windows._process(ws, self.jobs, self.root, out, [], None, {}, False,
                                 cancelled, self.log)
            ws.send.assert_not_called()
            if not messages:
                ws.recv.assert_not_called()

    def test_decode_saved_session_without_running_its_script_or_opening_game(self):
        root = self.root / "saved"
        root.mkdir()
        def local(path):
            return "C:/test/" + path.name

        with patch.object(windows, "_safe", side_effect=local):
            script = windows._write_script(root, self.demo, self.jobs, "ws://127.0.0.1:10000/local")
            with script.open("a", encoding="utf8") as data:
                data.write("\nthrow new Error('Do not evaluate');\n")
            for job in self.jobs:
                clip = root / job.key
                (clip / "take0000").mkdir(parents=True)
                (clip / "frames.json").write_text('[{"valid": true}]')
            with patch.object(windows, "_save_view") as save:
                windows.run(self.demo, self.out, mode="full", recording=root, log=self.log)
                self.assertEqual(save.call_count, 2)
                self.assertEqual(save.call_args.args[2], [{"valid": True}])
            self.tasks.check_output.assert_not_called()
            self.record.assert_not_called()
            self.find.assert_not_called()
            with self.assertRaisesRegex(ValueError, "must match"):
                windows.run(self.root / "wrong.dem", self.root / "other", mode="full",
                            recording=root, log=self.log)


if __name__ == "__main__":
    unittest.main()
