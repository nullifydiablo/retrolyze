"""Deterministic tests of replay planning without bundling a private recording."""

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from framesift import winplan


class Rows(list):
    def to_dict(self, orient):
        assert orient == "records"
        return list(self)


class Demo:
    def __init__(self):
        self.events = {
            "round_start": [{"tick": 0, "round": 1}, {"tick": 230, "round": 1},
                            {"tick": 800, "round": 2}, {"tick": 900, "round": 3}],
            "round_freeze_end": [{"tick": 100}, {"tick": 350}, {"tick": 1000}],
            "round_end": [{"tick": 150}, {"tick": 650}, {"tick": 1300}],
            "round_officially_ended": [{"tick": 790}, {"tick": 790}],
            "cs_win_panel_match": [{"tick": 1340}],
            "player_death": [{"tick": 480, "user_steamid": "11"}],
            "player_disconnect": [{"tick": 1050, "xuid": "12"}],
            "player_blind": [{"tick": 382, "user_steamid": "11", "blind_duration": .5},
                             {"tick": 395, "user_steamid": "11", "blind_duration": .51},
                             {"tick": 470, "user_steamid": "11", "blind_duration": 2}],
        }
        self.rows = [
            dict(tick=tick, steamid=ident, user_id=uid, name="viewer", team_num=team,
                 is_alive=True, is_warmup_period=False, game_time=(tick + 6400) / 64)
            for tick, ident, uid, team in [(350, 12, 9, 2), (350, 11, 0, 3), (1000, 11, 0, 2), (1000, 12, 9, 3)]
        ]

    def parse_header(self):
        return dict(map_name="de_test", patch_version="12345", server_name="private")

    def parse_events(self, names):
        return [(k, Rows(v)) for k, v in self.events.items() if k in names]

    def parse_ticks(self, names, *, ticks):
        return Rows(x for x in self.rows if x["tick"] in ticks)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.demo = Demo()
        patcher = patch.object(winplan, "_parser", return_value=self.demo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_restarts_round_gaps_sides_and_clocks(self):
        plans = winplan.plan_demo("test.dem")
        self.assertEqual([(c.round_idx, c.pov_idx, c.team_side, c.steamid) for c in plans],
                         [(0, 0, "CT", "11"), (0, 1, "T", "12"), (2, 0, "T", "11"), (2, 1, "CT", "12")])
        self.assertEqual([c.end_tick for c in plans], [480, 790, 1340, 1050])
        self.assertEqual(plans[0].start_tick, 350)
        self.assertEqual(plans[1].player_slot, 10)
        self.assertEqual(plans[1].user_id, 9)
        self.assertEqual(plans[1].server_tick(360), 6760)
        json.dumps([asdict(c) for c in plans], allow_nan=False)
        self.assertEqual(winplan.demo_info("test.dem"), dict(map_name="de_test", patch_version="12345"))

    def test_death_and_merged_blind_times(self):
        clip = winplan.plan_demo("test.dem")[0]
        self.assertEqual(clip.blind_intervals, ((382, 428), (470, 480)))
        self.assertFalse(clip.usable(349))
        self.assertTrue(clip.usable(350))
        self.assertTrue(clip.usable(381.9))
        self.assertFalse(clip.usable(382))
        self.assertFalse(clip.usable(427.9))
        self.assertTrue(clip.usable(428))
        self.assertFalse(clip.usable(480))

    def test_warmup_dead_and_bot_rows_excluded(self):
        self.demo.rows[0]["is_warmup_period"] = True
        self.demo.rows[1]["is_alive"] = False
        self.demo.rows[2]["steamid"] = 0
        clips = winplan.plan_demo("test.dem")
        self.assertEqual([c.round_number for c in clips], [3])
        self.assertEqual(clips[0].steamid, "12")

    def test_inconsistent_clock_is_unknown(self):
        self.demo.rows[0]["game_time"] += 1
        with self.assertRaisesRegex(ValueError, "clock"):
            winplan.plan_demo("test.dem")[0].server_tick(350)

    def test_duplicate_slot_and_no_freeze_fail_loudly(self):
        self.demo.rows[0]["user_id"] = 0
        with self.assertRaisesRegex(ValueError, "controller"):
            winplan.plan_demo("test.dem")
        self.demo.events.pop("round_freeze_end")
        with self.assertRaisesRegex(ValueError, "complete rounds"):
            winplan.plan_demo("test.dem")

    def test_smoke_centres_and_reused_entities(self):
        self.demo.events["smokegrenade_detonate"] = [
            dict(tick=t, entityid=25, x=15.5, y=20, z=-70) for t in [101, 400, 1100]
        ]
        self.demo.events["smokegrenade_expired"] = [dict(tick=200, entityid=25), dict(tick=665, entityid=25)]
        smokes = winplan.plan_smokes("test.dem")
        self.assertEqual(smokes, [
            dict(start=400, end=665, center=[15.5, 20, -10]),
            dict(start=1100, end=1340, center=[15.5, 20, -10]),
        ])
        json.dumps(smokes, allow_nan=False)
        self.demo.events["smokegrenade_detonate"][1]["x"] = float("nan")
        with self.assertRaisesRegex(ValueError, "position"):
            winplan.plan_smokes("test.dem")

    def test_preview_avoids_blindness_and_selects_nearby_in_view_enemy(self):
        viewer = winplan.Clip(0, 2, 3, "101", "CT", 320, 760, ((480, 540),))
        enemy = winplan.Clip(0, 0, 1, "102", "T", 320, 670)
        job = winplan.Job(viewer, (enemy,), 320, 750)
        poses = Rows()
        for t, x in ((400, 1200), (477, 10), (500, 25), (604, 175), (612, -25), (676, 20)):
            poses.extend([dict(tick=t, steamid=101, is_alive=True, X=0, Y=0, Z=0, pitch=0, yaw=0),
                          dict(tick=t, steamid=102, is_alive=True, X=x, Y=0, Z=10)])
        self.demo.parse_ticks = Mock(return_value=poses)
        self.demo.parse_events = Mock(side_effect=AssertionError("Preview requested events"))
        choice = winplan.test_job(Path("test.dem"), [job])
        self.assertEqual(choice.key, "r01-pov02")
        self.assertEqual(choice.end - choice.start, 128)
        self.assertTrue(choice.start <= 604 < choice.end)
        self.assertTrue(all(viewer.usable(tick) for tick in range(choice.start, choice.end)))
        self.assertEqual(job.start, 320)

    def test_preview_excludes_dead_and_behind_camera(self):
        viewer = winplan.Clip(0, 0, 3, "101", "CT", 0, 128)
        enemy = winplan.Clip(0, 1, 1, "102", "T", 0, 128)
        self.demo.parse_ticks = Mock(return_value=Rows([
            dict(tick=0, steamid=101, is_alive=True, X=0, Y=0, Z=0, pitch=0, yaw=0),
            dict(tick=0, steamid=102, is_alive=True, X=-50, Y=0, Z=0),
            dict(tick=8, steamid=101, is_alive=True, X=0, Y=0, Z=0, pitch=0, yaw=0),
            dict(tick=8, steamid=102, is_alive=False, X=50, Y=0, Z=0),
        ]))
        with self.assertRaisesRegex(ValueError, "No nearby"):
            winplan.test_job(Path("test.dem"), [winplan.Job(viewer, (enemy,), 0, 128)])

    def test_preview_prefers_confirmed_direction_and_handles_short_clip(self):
        viewer = winplan.Clip(2, 1, 3, "101", "CT", 500, 550)
        enemy = winplan.Clip(2, 0, 1, "102", "T", 500, 550)
        view = dict(tick=500, steamid=101, is_alive=True, X=0, Y=0, Z=0, pitch=0, yaw=90)
        other = dict(tick=500, steamid=102, is_alive=True, X=0, Y=100, Z=10)
        seen = winplan._encounter(view, {**other, winplan._SPOTTERS: [101]}, "101")
        self.assertGreater(seen, winplan._encounter(view, other, "101"))
        self.demo.parse_ticks = Mock(return_value=Rows([view, other]))
        job = winplan.Job(viewer, (enemy,), 480, 580)
        result = winplan.test_job(Path("test.dem"), [job])
        self.assertEqual((result.start, result.end), (500, 550))


class FileTests(unittest.TestCase):
    def test_missing_or_invalid_header(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "example.dem"
            with self.assertRaisesRegex(ValueError, "unpacked"):
                winplan.plan_demo(path)
            path.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "PBDEMS2"):
                winplan.plan_demo(path)


if __name__ == "__main__":
    unittest.main()
