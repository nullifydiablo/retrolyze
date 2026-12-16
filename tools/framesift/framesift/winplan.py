"""Plan offline playback from the Windows demoparser2 wheel.

All intervals are [start, end) on the demo's 64 Hz timeline, as used by
demo_gototick. They are neither video frame indexes nor absolute server ticks.
No game process, display, or renderer is needed for planning.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
import math
from pathlib import Path
import re


@dataclass(frozen=True, slots=True)
class Clip:
    """One living POV, with a stable zero-based POV index across team changes.

    player_slot follows CounterStrike-Dataset's one-based controller convention
    (user_id + 1). user_id retains the raw demoparser2 value. Use the Steam ID
    to check identity when changing cameras. Names are untrusted display text.
    """

    round_idx: int
    pov_idx: int
    player_slot: int
    steamid: str
    team_side: str
    start_tick: int
    end_tick: int
    blind_intervals: tuple[tuple[int, int], ...] = ()
    name: str = ""
    user_id: int = -1
    round_number: int = 0
    server_tick_offset: int | None = None

    def usable(self, tick: float) -> bool:
        return (self.start_tick <= tick < self.end_tick
                and not any(a <= tick < b for a, b in self.blind_intervals))

    def server_tick(self, tick: int) -> int:
        """Convert a demo tick using this round's sampled game clock."""
        if self.server_tick_offset is None:
            raise ValueError("No consistent server clock offset for this round")
        return tick + self.server_tick_offset


@dataclass(frozen=True, slots=True)
class Job:
    viewer: Clip
    enemies: tuple[Clip, ...]
    start: int
    end: int

    @property
    def key(self) -> str:
        return f"r{self.viewer.round_idx + 1:02d}-pov{self.viewer.pov_idx:02d}"


_SPOTTERS = "CCSPlayerPawn.m_bSpottedByMask"


def _unblinded(job):
    start = max(job.viewer.start_tick, job.start)
    end = min(job.viewer.end_tick, job.end)
    for left, right in job.viewer.blind_intervals:
        if start < min(left, end):
            yield start, min(left, end)
        start = max(start, right)
    if start < end:
        yield start, end


def _encounter(view, other, viewer_id):
    """Rank centred, nearby figures for preview. Only the recorded mask confirms visibility."""
    def point(row, fraction):
        height = 64.0 - 18.0 * float(row.get("duck_amount", 0))
        return row["X"], row["Y"], row["Z"] + fraction * height

    delta = tuple(b - a for a, b in zip(point(view, 1), point(other, .84)))
    distance = math.hypot(*delta)
    if not math.isfinite(distance) or distance < 1:
        return 0.0
    pitch, yaw = math.radians(view["pitch"]), math.radians(view["yaw"])
    if not math.isfinite(pitch) or not math.isfinite(yaw):
        return 0.0
    direction = math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), -math.sin(pitch)
    alignment = sum(a * b for a, b in zip(delta, direction)) / distance
    # A narrow inner cone leaves margins for the aspect ratio and animated pose.
    edge = math.cos(math.radians(4 if view.get("is_scoped") else 25))
    if alignment <= edge:
        return 0.0
    observers = other.get(_SPOTTERS)
    seen = isinstance(observers, (list, tuple)) and viewer_id in map(str, observers)
    weight = 8.0 if seen else 1.0
    return weight * ((alignment - edge) / (1 - edge)) ** 2 / (1 + (distance / 800) ** 2)


def test_job(demo: Path, jobs: list[Job]) -> Job:
    """Choose up to two seconds in the first three available rounds using only replay poses.

    Per-observer radar flags can increase a candidate's rank. A preview can
    still be obstructed, so these hints never create visibility labels.
    """
    early = sorted({job.viewer.round_idx for job in jobs if job.enemies})[:3]
    spans = [(job, a, b) for job in jobs if job.viewer.round_idx in early and job.enemies
             for a, b in _unblinded(job)]
    if not spans:
        raise ValueError("No unblinded preview with opponents in the first playable rounds")
    ticks = sorted({t for _, a, b in spans for t in range(a, b, 8)})
    table = _parser(demo).parse_ticks(
        ["X", "Y", "Z", "pitch", "yaw", "is_alive", "is_scoped", "duck_amount", _SPOTTERS],
        ticks=ticks,
    )
    snapshots = {(int(row["tick"]), str(row["steamid"])): row
                 for row in table.to_dict("records") if row["is_alive"]}
    choice, best = None, None
    for job, a, b in spans:
        scores = {}
        for tick in range(a, b, 8):
            view = snapshots.get((tick, job.viewer.steamid))
            if view is None:
                continue
            for enemy in job.enemies:
                if enemy.team_side == job.viewer.team_side or not enemy.start_tick <= tick < enemy.end_tick:
                    continue
                other = snapshots.get((tick, enemy.steamid))
                if other is not None:
                    score = _encounter(view, other, job.viewer.steamid)
                    if score > scores.get(tick, 0):
                        scores[tick] = score
        length = min(128, b - a)
        for tick, peak in scores.items():
            start = max(a, min(tick - length // 2, b - length))
            support = sum(scores.get(sample, 0) for sample in range(tick - 64, tick + 64, 8)
                          if start <= sample < start + length)
            rank = (length == 128, peak + support / 8, -tick)
            if best is None or rank > best:
                choice, best = replace(job, start=start, end=start + length), rank
    if choice is None:
        raise ValueError("No nearby opponent facing the camera in the first playable rounds. Try full export.")
    return choice


def _parser(path):
    demo = Path(path)
    if not demo.is_file() or demo.suffix.lower() != ".dem":
        raise ValueError("Select a local unpacked CS2 .dem file")
    with demo.open("rb") as stream:
        if stream.read(8) != b"PBDEMS2\x00":
            raise ValueError("Expected an unpacked CS2 demo with a PBDEMS2 header")
    try:
        from demoparser2 import DemoParser
    except ImportError as exc:
        raise RuntimeError("Install demoparser2==0.42.2 and its dependencies for Windows planning") from exc
    return DemoParser(str(demo.resolve()))


def demo_info(path) -> dict:
    """Only expose map and version metadata. Keep server and client names private."""
    header = _parser(path).parse_header()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", header.get("map_name") or ""):
        raise ValueError("Missing or unsupported map name")
    fields = ("map_name", "patch_version", "demo_version_name", "demo_version_guid", "fullpackets_version")
    return {key: header[key] for key in fields if key in header}


_ROUND_EVENTS = ("round_start", "round_freeze_end", "round_end", "round_officially_ended",
                 "cs_win_panel_match", "cs_intermission")


def _events(parser, *names):
    # The parser generates round_start and round_end even when list_game_events
    # omits them. Missing optional events are normal, e.g. a round with no smoke.
    return {key: table.to_dict("records")
            for key, table in parser.parse_events([*_ROUND_EVENTS, *names])}


def _rounds(events):
    """Use the last attempt of each numbered round, preserving gaps in the numbering."""
    starts = sorted({(int(row["tick"]), int(row["round"])) for row in events.get("round_start", [])})
    latest = {number: tick for tick, number in starts}
    freezes = sorted({int(row["tick"]) for row in events.get("round_freeze_end", [])})
    results = sorted({int(row["tick"]) for row in events.get("round_end", [])})
    transitions = sorted({int(row["tick"]) for event in _ROUND_EVENTS[3:] for row in events.get(event, [])})
    for i, (start, number) in enumerate(starts):
        if number < 1 or latest[number] != start:
            continue
        next_start = starts[i + 1][0] if i + 1 < len(starts) else None
        limit = next_start if next_start is not None else math.inf
        live = max((tick for tick in freezes if start <= tick < limit), default=None)
        if live is None:
            continue
        result = next((tick for tick in results if live < tick < limit), None)
        if result is None:
            continue
        # A surviving camera can still show gameplay during the post-result interval.
        end = next((tick for tick in transitions if result <= tick <= limit), next_start or result + 1)
        yield number, live, end


def _steam(value):
    # Python floats would truncate a 64-bit Steam ID. Never infer a match from one.
    raw = str(value)
    return raw if raw.isascii() and raw.isdecimal() and int(raw) > 0 else None


def _blind_intervals(spans, first, stop):
    result = []
    for start, end in sorted(spans):
        start, end = max(first, start), min(stop, end)
        if end <= start:
            continue
        if result and start <= result[-1][1]:
            start, end = result[-1][0], max(result.pop()[1], end)
        result.append((start, end))
    return tuple(result)


def _plan(events, rounds, snapshots):
    stops = defaultdict(list)
    blinded = defaultdict(list)
    for kind in ("player_death", "player_disconnect"):
        for row in events.get(kind, []):
            player = _steam(row.get("user_steamid")) or _steam(row.get("xuid"))
            if player:
                stops[player].append(int(row["tick"]))
    for row in events.get("player_blind", []):
        player = _steam(row.get("user_steamid"))
        duration = float(row["blind_duration"])
        if player and math.isfinite(duration) and duration > 0:
            first = int(row["tick"])
            blinded[player].append((first, first + math.ceil(duration * 64)))

    roster = defaultdict(dict)
    offsets = defaultdict(set)
    for row in snapshots:
        tick = int(row["tick"])
        time = row.get("game_time")
        if time is not None and math.isfinite(time):
            offsets[tick].add(round(time * 64) - tick)
        player = _steam(row.get("steamid"))
        if (not player or row.get("is_warmup_period", False) or not row["is_alive"]
                or row["team_num"] not in (2, 3)):
            continue
        if player in roster[tick]:
            raise ValueError(f"Duplicate camera snapshot on demo tick {tick}")
        roster[tick][player] = row
    identities = sorted({player for _, start, _ in rounds for player in roster[start]}, key=int)
    indices = {player: index for index, player in enumerate(identities)}
    clips = []
    for number, start, boundary in rounds:
        values = offsets[start] | offsets[boundary - 1]
        offset = next(iter(values)) if len(values) == 1 and offsets[start] else None
        slots = set()
        for player in sorted(roster[start], key=int):
            row = roster[start][player]
            user = int(row["user_id"])
            if user < 0 or user in slots:
                raise ValueError(f"Ambiguous controller ID at demo tick {start}")
            slots.add(user)
            end = min((t for t in stops[player] if start <= t < boundary), default=boundary)
            if end <= start:
                continue
            clips.append(Clip(
                round_idx=number - 1, round_number=number, pov_idx=indices[player],
                player_slot=user + 1, user_id=user, steamid=player, name=str(row.get("name") or ""),
                team_side="T" if row["team_num"] == 2 else "CT", start_tick=start, end_tick=end,
                blind_intervals=_blind_intervals(blinded[player], start, end), server_tick_offset=offset,
            ))
    if not clips:
        raise ValueError("No living player cameras in complete, non-warmup rounds")
    return clips


def plan_demo(path) -> list[Clip]:
    """Read playable round boundaries and player events in a local CS2 replay."""
    parser = _parser(path)
    events = _events(parser, "player_death", "player_disconnect", "player_blind")
    rounds = list(_rounds(events))
    if not rounds:
        raise ValueError("No complete rounds with freeze-end events")
    ticks = sorted({tick for _, start, stop in rounds for tick in (start, stop - 1)})
    snapshots = parser.parse_ticks(["team_num", "is_alive", "user_id", "is_warmup_period", "game_time"],
                                   ticks=ticks)
    return _plan(events, rounds, snapshots.to_dict("records"))


def plan_smokes(path) -> list[dict]:
    """Approximate centres and [start, end) demo ticks. Missing expiry lasts to round end."""
    events = _events(_parser(path), "smokegrenade_detonate", "smokegrenade_expired")
    rounds = list(_rounds(events))
    expiry = defaultdict(list)
    for row in events.get("smokegrenade_expired", []):
        expiry[int(row["entityid"])].append(int(row["tick"]))
    output = []
    for row in sorted(events.get("smokegrenade_detonate", []), key=lambda item: item["tick"]):
        start = int(row["tick"])
        end = next((stop for _, live, stop in rounds if live <= start < stop), None)
        if end is None:
            continue
        end = min((t for t in expiry[int(row["entityid"])] if start < t < end), default=end)
        center = [float(row["x"]), float(row["y"]), float(row["z"]) + 60.0]
        if not all(map(math.isfinite, center)):
            raise ValueError(f"Missing smoke position at demo tick {start}")
        output.append(dict(start=start, end=end, center=center))
    return output
