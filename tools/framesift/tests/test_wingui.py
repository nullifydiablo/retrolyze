"""GUI worker and selection tests. No graphical display or game required."""

from datetime import datetime
from pathlib import Path
from queue import Queue
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    from framesift import wingui
except ModuleNotFoundError as exc:
    if exc.name not in {"tkinter", "_tkinter"}:
        raise
    raise unittest.SkipTest("Tk is unavailable on this host") from exc


class WindowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.demo = self.root / "sample replay.dem"
        self.demo.touch()
        self.out = self.root / "export"
        self.events = Queue()
        self.stop = threading.Event()
        self.windows = SimpleNamespace(run=Mock(), find_game=Mock())
        modules = patch.dict(sys.modules, {"framesift.windows": self.windows})
        modules.start()
        self.addCleanup(modules.stop)

    def test_new_folder_is_short_and_collision_safe(self):
        now = datetime(2026, 12, 16, 9, 3, 2)
        target = wingui._fresh_output(self.root, self.demo, now=now)
        self.assertEqual(target.name, "sample-replay-20261216-090302")
        self.assertFalse(target.exists())
        target.mkdir()
        alternate = wingui._fresh_output(self.root, self.demo, now=now)
        self.assertEqual(alternate.name, target.name + "-2")
        self.assertFalse(alternate.exists())
        self.assertLess(len(wingui._fresh_output(self.root, Path("a" * 110 + ".dem")).name), 50)

    def test_demo_browser_location(self):
        game = self.root / "game"
        (game / "csgo").mkdir(parents=True)
        self.windows.find_game.return_value = game / "bin/win64/cs2.exe"
        self.assertEqual(wingui._demo_folder(), game / "csgo")
        self.windows.find_game.side_effect = FileNotFoundError("no install")
        with patch.object(wingui, "_documents", return_value=self.root):
            self.assertEqual(wingui._demo_folder(), self.root)

    def test_validate_files_without_creating_output(self):
        self.assertEqual(wingui._inputs(f'"{self.demo}"', str(self.out), "test"), (self.demo, self.out))
        self.assertFalse(self.out.exists())
        self.out.mkdir()
        with self.assertRaisesRegex(ValueError, "new output"):
            wingui._inputs(str(self.demo), str(self.out), "full")
        with self.assertRaisesRegex(ValueError, "demo"):
            wingui._inputs(str(self.root / "absent.dem"), str(self.out), "plan")
        wingui._inputs(str(self.demo), str(self.out), "plan")

    def test_plan_keeps_rays_off_and_reports_estimate(self):
        result = dict(map="de_example", views=1, players=10, rounds=18, frames=23000)

        def plan(source, destination, **kw):
            self.assertFalse(kw["rays"])
            self.assertEqual(kw["mode"], "plan")
            kw["log"]("Reading")
            return result

        self.windows.run.side_effect = plan
        wingui._execute(self.demo, self.out, "plan", True, self.stop, self.events)
        self.assertEqual(self.events.get_nowait(), ("log", "Reading"))
        self.assertEqual(self.events.get_nowait(), ("done", result))
        self.assertIn("23,000 estimated frames", wingui._summary("plan", result))
        self.assertFalse(self.out.exists())

    def test_export_forwards_user_choice_and_cancellation(self):
        for mode, rays in (("test", False), ("full", True)):
            self.windows.run.return_value = {"crops": 2}
            wingui._execute(self.demo, self.out, mode, rays, self.stop, self.events)
            args = self.windows.run.call_args.kwargs
            self.assertIs(args["cancelled"], self.stop)
            self.assertIs(args["rays"], rays)
            self.assertEqual(args["mode"], mode)
            self.assertEqual(self.events.get_nowait(), ("done", {"crops": 2}))
        self.windows.run.side_effect = RuntimeError("CS2 is open")
        wingui._execute(self.demo, self.out, "test", False, self.stop, self.events)
        self.assertEqual(self.events.get_nowait(), ("error", "CS2 is open"))
        self.stop.set()
        wingui._execute(self.demo, self.out, "full", False, self.stop, self.events)
        self.assertEqual(self.events.get_nowait(), ("cancelled", None))

    def test_close_signals_cancellation_without_waiting(self):
        frame = SimpleNamespace(window=Mock(), stop=self.stop)
        wingui._Window._close(frame)
        self.assertTrue(self.stop.is_set())
        frame.window.destroy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
