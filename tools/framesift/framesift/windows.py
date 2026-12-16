"""Local Windows CS2 demo planner and HLAE replay exporter."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading

from .winplan import Job, demo_info, plan_demo, plan_smokes, test_job
from .winframes import frames
from .export import export
from .raycast import AwpyScene
from .winrays import resolve_mesh


def portable_maps():
    if getattr(sys, "frozen", False):
        cache = Path(sys.executable).parent / "maps"
        if cache.is_dir():
            return cache
    return None


def _steam():
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                return Path(winreg.QueryValueEx(key, "SteamPath")[0])
        except OSError:
            pass
    return Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"


def find_game():
    steam = _steam()
    libraries = [steam]
    paths = steam / "steamapps/libraryfolders.vdf"
    if paths.is_file():
        libraries.extend(Path(p.replace("\\\\", "\\")) for p in re.findall(
            r'"path"\s*"([^"]+)"', paths.read_text(encoding="utf8", errors="replace")))
    for path in libraries:
        game = path / "steamapps/common/Counter-Strike Global Offensive/game/bin/win64/cs2.exe"
        if game.is_file():
            return game.resolve()
    raise FileNotFoundError("CS2 was not found in your Steam libraries.")


def jobs_for(clips):
    return [Job(p, tuple(q for q in clips if p.round_idx == q.round_idx and p.team_side != q.team_side),
                p.start_tick, p.end_tick) for p in clips]


def _safe(path):
    path = path.resolve().as_posix()
    if not re.fullmatch(r'[a-zA-Z]:/[^";{}<>|?*\x00-\x1f]+', path):
        raise ValueError("Use a local drive path without quotes, semicolons or braces.")
    return path


def _renderer(path):
    hlae = (path or Path(sys.executable).parent / "HLAE/HLAE.exe").resolve()
    dll = hlae.parent / "x64/AfxHookSource2.dll"
    for binary, digest in [(hlae, "d492a6cedf4ddc1a6e79e0f4435ef25b711ad1b3978d0af3ad676f65a7813206"),
                           (dll, "e36e1d6a19ebb7913b9e227a37bb0cf982ba895484ad9a83ac8beaf99d2ffea6")]:
        with binary.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError("Please use the verified HLAE 2.193.2 installation.")
    with (hlae.parent / "ffmpeg/bin/ffmpeg.exe").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != "2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3":
            raise ValueError("Expected the Windows x64 FFmpeg binary from imageio-ffmpeg 0.6.0.")
    return hlae, dll


def _launch(game, hlae, script, debug=False):
    exe, library = _renderer(hlae)
    args = "-steam -insecure -sw -w 1280 -h 720 -novid -nojoy -afxDisableSteamStorage"
    if debug:
        args += " -condebug"
    args += ' +mirv_script_load "' + _safe(script) + '"'
    env = dict(os.environ, SteamPath=str(_steam()), SteamAppId="730", SteamClientLaunch="1",
               SteamGameId="730", SteamOverlayGameId="730")
    # Keep a frozen app's private DLL directory out of the external renderer.
    if getattr(sys, "frozen", False):
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        result = subprocess.run([str(exe), "-customLoader", "-noConfig", "-noGui", "-autoStart",
                                 "-hookDllPath", str(library), "-programPath", str(game),
                                 "-cmdLine", args], cwd=exe.parent, env=env, timeout=90)
        if result.returncode:
            raise RuntimeError(f"HLAE failed to start CS2 (code {result.returncode}).")
    finally:
        if getattr(sys, "frozen", False):
            ctypes.windll.kernel32.SetDllDirectoryW(sys._MEIPASS)


def _job_plan(root, jobs):
    return [
        dict(pov=j.viewer.steamid, start=j.start, end=j.end, output=_safe(root / j.key),
             enemies=[p.steamid for p in j.enemies]) for j in jobs]


def _write_script(root, demo, jobs, url):
    plan = dict(url=url, demo=_safe(demo), fps=64, quit=True, jobs=_job_plan(root, jobs))
    script = root / "session.js"
    source = Path(__file__).with_name("record.js").read_text(encoding="utf8")
    script.write_text("globalThis.FRAMESIFT = " + json.dumps(plan) + ";\n" + source, encoding="utf8")
    return script


def _save_view(take, job, metadata, out, index, smokes, scene, report, cancelled, log):
    log(f"Processing {len(metadata):,} recorded frames…")
    dest = Path("clips") / job.key
    stats = export(frames(take, job, metadata, smokes, cancelled), out / dest, scene)
    with (out / dest / "annotations.jsonl").open(encoding="utf8") as part:
        for line in part:
            row = json.loads(line)
            for field in ("image", "cutout"):
                row[field] = (dest / row[field]).as_posix()
            index.write(json.dumps(row, separators=(",", ":")) + "\n")
    index.flush()
    report["views"] += 1
    report["frames"] += stats["frames"]
    report["crops"] += stats["crops"]
    stats["in_range_frames"] = sum(bool(m.get("valid")) for m in metadata)
    stats["tick_interval"] = [job.start, job.end]
    report["clips"][job.key] = stats
    log(f'{stats["crops"]:,} crops saved for {job.key}')


def _reprocess(root, demo, jobs, out, smokes, scene, report, cancelled, log):
    # Read the JSON literal only. Never execute scripts from a retained recording.
    root = root.resolve()
    with (root / "session.js").open(encoding="utf8") as script:
        first = script.readline().strip()
    plan = json.loads(first.removeprefix("globalThis.FRAMESIFT = ").removesuffix(";"))
    expected = _job_plan(root, jobs)
    if (plan["demo"] != _safe(demo) or plan["fps"] != 64 or len(plan["jobs"]) != len(expected)
            or any(a[key] != b[key] for a, b in zip(plan["jobs"], expected, strict=True)
                   for key in ("pov", "start", "end", "enemies"))):
        raise ValueError("Original demo path, mode, time ranges and players must match the saved session.")
    out.mkdir(parents=True)
    with (out / "annotations.jsonl").open("x", encoding="utf8", newline="\n") as index:
        for job in jobs:
            clip = root / job.key
            metadata = json.loads((clip / "frames.json").read_text(encoding="utf8"))
            takes = list(clip.glob("take[0-9]*"))
            if len(takes) != 1 or not takes[0].resolve().is_relative_to(root):
                raise ValueError(f"Expected one recording folder for {job.key}")
            _save_view(takes[0], job, metadata, out, index, smokes, scene, report, cancelled, log)


def _process(ws, jobs, root, out, smokes, scene, report, keep, cancelled, log):
    with (out / "annotations.jsonl").open("x", encoding="utf8", newline="\n") as index:
        for n, job in enumerate(jobs):
            log(f"View {n + 1}/{len(jobs)}   {job.key}   ticks {job.start} to {job.end - 1}")
            clip = root / job.key
            take, metadata = None, []
            while True:
                if cancelled.is_set():
                    raise InterruptedError("Stopped")
                message = json.loads(ws.recv(timeout=180))
                kind = message["type"]
                if kind == "error":
                    raise RuntimeError(message["message"])
                if kind == "status":
                    log(str(message["message"]))
                    continue
                if message.get("job") != n:
                    raise ValueError("Unexpected recorder view")
                if kind == "start" and take is None:
                    take = Path(message["takeFolder"]).resolve()
                    if not take.is_relative_to(clip.resolve()):
                        raise ValueError("Recorder wrote outside this view's folder")
                    log("Recording RGB and visibility layers…")
                elif kind == "frame" and take and message["index"] == len(metadata):
                    metadata.append(message)
                elif kind == "end" and take and message["frames"] == len(metadata):
                    break
                else:
                    raise ValueError(f"Out-of-order recorder message {kind} at frame {len(metadata)}")
            if keep:
                (clip / "frames.json").write_text(json.dumps(metadata), encoding="utf8")
            _save_view(take, job, metadata, out, index, smokes, scene, report, cancelled, log)
            if not keep:
                for video in take.glob("*/video.mkv"):
                    if video.resolve().is_relative_to(root):
                        video.unlink()
            ws.send("next")
        last = json.loads(ws.recv(timeout=30))
        if last.get("type") != "done":
            raise RuntimeError(last.get("message", "Recorder ended unexpectedly"))


def _record(demo, out, jobs, smokes, game, hlae, scene, report, keep, cancelled, log):
    from websockets.sync.server import serve

    token = "/" + secrets.token_urlsafe(24)
    connected, done = threading.Event(), threading.Event()
    active, errors = [], []

    def receive(ws):
        if ws.request.path != token or connected.is_set():
            ws.close(1008)
            return
        active.append(ws)
        connected.set()
        try:
            _process(ws, jobs, root, out, smokes, scene, report, keep, cancelled, log)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    with ExitStack() as stack:
        if keep:
            root = out / "recording"
            root.mkdir()
        else:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=out, prefix="takes-",
                                                                       ignore_cleanup_errors=True)))
        server = serve(receive, "127.0.0.1", 0, ping_interval=None, compression=None, close_timeout=2)
        url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}{token}"
        script = _write_script(root, demo, jobs, url)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join, 3)
        stack.callback(server.shutdown)
        log("Opening CS2 for offline replay. Keep its window open until recording finishes.")
        _launch(game, hlae, script, keep)
        for _ in range(1800):
            if connected.wait(.1):
                break
            if cancelled.is_set():
                raise InterruptedError("Stopped")
        else:
            raise TimeoutError("No response from HLAE. Check Steam, CS2 compatibility and the recording console.")
        while not done.wait(.25):
            if cancelled.is_set():
                active[0].close()
                done.wait(50)
                raise InterruptedError("Stopped")
        if errors:
            raise errors[0]


def run(demo, out, *, mode="plan", log=print, cancelled=None, rays=False, hlae=None,
        keep=False, cache=None, mesh=None, recording=None):
    if mode not in {"plan", "test", "full"}:
        raise ValueError("Choose plan, test or full")
    demo = Path(demo).resolve()
    cancelled = cancelled or threading.Event()
    info = demo_info(demo)
    clips = plan_demo(demo)
    jobs = jobs_for(clips)
    report = dict(map=info["map_name"], players=len({p.pov_idx for p in clips}),
                  rounds=len({p.round_idx for p in clips}), views=len(jobs),
                  frames=sum(j.end - j.start for j in jobs), mode=mode, complete=True)
    log(f'{report["rounds"]} rounds, {report["views"]} views, about {report["frames"]:,} frames at 64 fps')
    if mode == "plan":
        return report
    if sys.platform != "win32":
        raise RuntimeError("Recording requires Windows and Steam.")
    out = Path(out).resolve()
    if out.exists():
        raise FileExistsError("Choose a new output folder")
    game = find_game() if recording is None or rays or mesh else None
    if mode == "test":
        jobs = [test_job(demo, jobs)]
    smokes = plan_smokes(demo)
    scene = None
    if rays or mesh:
        log("Checking map geometry…")
        settings = (game.parents[2] / "csgo/steam.inf").read_text(encoding="utf8")
        version = re.search(r"ClientVersion\s*=\s*(\d+)", settings)
        if not version:
            raise ValueError("No CS2 ClientVersion found")
        cache = cache or portable_maps() or Path(os.environ["LOCALAPPDATA"]) / "FrameSift/maps"
        path = resolve_mesh(report["map"], version=int(version[1]), mesh=mesh,
                            cache_dir=cache, allow_download=rays)
        if path is None:
            raise FileNotFoundError("No matching map geometry. Disable additional rays or supply --mesh.")
        scene = AwpyScene(path)
        log("Loaded " + path.name)
    if cancelled.is_set():
        raise InterruptedError("Stopped")
    report.update(views=0, crops=0, frames=0, clips={}, raycasts=bool(scene), complete=False)
    if recording is not None:
        _reprocess(recording, demo, jobs, out, smokes, scene, report, cancelled, log)
    else:
        processes = subprocess.check_output(["tasklist.exe", "/FO", "CSV", "/NH"],
                                            creationflags=subprocess.CREATE_NO_WINDOW).lower()
        if b'"cs2.exe"' in processes or b'"steam.exe"' not in processes:
            raise RuntimeError("Close CS2 and leave Steam running before recording.")
        out.mkdir(parents=True)
        _record(demo, out, jobs, smokes, game, hlae, scene, report, keep, cancelled, log)
    report["complete"] = True
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", type=Path, required=True)
    parser.add_argument("--mode", choices=["plan", "test", "full"], default="plan")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--hlae", type=Path)
    parser.add_argument("--mesh", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--rays", action="store_true", help="Fetch verified geometry if needed")
    parser.add_argument("--keep", action="store_true", help="Keep raw lossless video and enable CS2 console logging")
    parser.add_argument("--recording", type=Path, help="Reprocess a --keep recording directory without launching CS2")
    parser.add_argument("--report", type=Path, help="Write status to a new JSON file")
    args = vars(parser.parse_args(argv))
    report = args.pop("report")
    if not args["out"] and args["mode"] != "plan":
        parser.error("Recording requires --out")
    if report and report.exists():
        parser.error("Report already exists")
    try:
        data = run(**args)
    except BaseException as exc:
        if report:
            report.write_text(json.dumps({"error": str(exc)}), encoding="utf8")
        raise
    if report:
        report.write_text(json.dumps(data, indent=2), encoding="utf8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
