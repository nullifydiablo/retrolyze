"""Prepare a local CS2 demo with CounterStrike-Dataset and analyse the recorded frames."""

from __future__ import annotations

import argparse
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys


def _local_path(value: str) -> Path:
    if "://" in value:
        raise argparse.ArgumentTypeError("Only local paths are supported")
    return Path(value).expanduser().resolve()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renderer", required=True, type=_local_path, help="CounterStrike-Dataset checkout")
    parser.add_argument("--demo", required=True, type=_local_path, help="Unpacked local CS2 .dem")
    parser.add_argument("--work", required=True, type=_local_path, help="Dedicated scratch directory")
    parser.add_argument("--out", required=True, type=_local_path, help="FrameSift output directory")
    parser.add_argument("--fps", type=int, choices=(32, 64), default=64)
    parser.add_argument("--containers", type=int, default=1, help="Concurrent local renderer containers")
    parser.add_argument("--rays", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--depth", action=argparse.BooleanOptionalAction, default=True,
                        help="Record aligned 16-bit depth for additional occlusion checks (default on)")
    parser.add_argument("--run", action="store_true", help="Start the local renderer. Default is plan only")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.demo.suffix != ".dem":
        parser.error("--demo must name an unpacked .dem file")
    if args.containers < 1:
        parser.error("--containers must be positive")
    if args.work == args.out or args.work == args.renderer or args.out == args.renderer:
        parser.error("Choose separate work, output and renderer directories")
    return args


def _check_host(args):
    if sys.platform != "linux" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise RuntimeError("Raw demo rendering requires Linux x86-64, NVIDIA and Docker. "
                           "For existing recordings use 'python -m framesift capture' instead.")
    if not args.demo.is_file():
        raise FileNotFoundError(f"Missing demo {args.demo}")
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        raise ValueError(f"Choose a new or empty --out directory. {args.out} already has content.")
    with args.demo.open("rb") as stream:
        if stream.read(8) != b"PBDEMS2\x00":
            raise ValueError("Expected an unpacked CS2 demo with a PBDEMS2 header")
    for relative in (".venv/bin/python", "src/CounterStrike/renderer/render.py", "configs/renderer/render.yaml"):
        path = args.renderer / relative
        if not path.is_file():
            raise FileNotFoundError(f"Missing {path}. Prepare the renderer checkout and .venv first.")


def _dispatch(args):
    """Use a separate interpreter so upstream imports and relative paths stay local."""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(Path(__file__).resolve().parents[1]),
                                        str(args.renderer / "src/CounterStrike")))
    env["PYTHONNOUSERSITE"] = "1"
    env["CS2_NONINTERACTIVE"] = "1"
    command = [
        str(args.renderer / ".venv/bin/python"), "-B", "-m", "framesift.demo", "--worker", "--run",
        "--demo", str(args.demo), "--work", str(args.work), "--out", str(args.out),
        "--renderer", str(args.renderer), "--fps", str(args.fps), "--containers", str(args.containers),
        "--rays" if args.rays else "--no-rays",
        "--depth" if args.depth else "--no-depth",
    ]
    return subprocess.run(command, cwd=args.renderer, env=env).returncode


def _write(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _check_client_build(game, renderer):
    """Compare ELF build IDs before parsing or rendering. No game process is needed."""
    source = renderer / "src/CounterStrike/renderer/capture/poses.cpp"
    supported = set(re.findall(r'\{\s*"([0-9a-f]{40})"\s*,', source.read_text(encoding="utf-8")))
    if not supported:
        raise ValueError("No supported Linux client build IDs found. Check the renderer revision in DEMOS.md.")
    clients = list(game.glob("bin/linux*/libclient.so"))
    if len(clients) != 1:
        raise FileNotFoundError(f"Expected one installed CS2 Linux client under {game / 'bin'}")
    notes = subprocess.run(["readelf", "--notes", str(clients[0])], env={**os.environ, "LC_ALL": "C"},
                           check=True, capture_output=True, text=True, errors="replace")
    match = re.search(r"Build ID:\s*([0-9a-fA-F]+)", notes.stdout)
    if not match:
        raise ValueError(f"Unable to verify the Linux build ID in {clients[0]}")
    build_id = match.group(1).lower()
    if build_id not in supported:
        raise ValueError(f"Unsupported Linux CS2 client build {build_id}. "
                         "This renderer requires one of the builds listed in its poses.cpp. See DEMOS.md.")


def _start_run(args, game_build, config):
    with args.demo.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    # Upstream reuses any clip that already has metadata. Never mix captures.
    args.work.mkdir(parents=True, exist_ok=True)
    marker = args.work / "framesift-run.json"
    identity = dict(demo_sha256=digest, game_build=game_build, render_config=config)
    if marker.is_file():
        if json.loads(marker.read_text()) != identity:
            raise ValueError("Demo, game build or render settings changed. Choose a new --work directory.")
    elif any(args.work.iterdir()):
        raise ValueError("Use an empty --work directory or resume an existing FrameSift run")
    else:
        _write(marker, identity)
    return digest


def _coverage(round_count, intervals, clips):
    """Include missing round attempts so that a partial plan is never reported as a full demo."""
    rounds = {index: [] for index in range(round_count)}
    for row in clips:
        rounds[int(row.round_idx)].append(int(row.pov_idx))
    return [
        dict(round_idx=index, has_playable_interval=index in intervals, pov_indices=sorted(views))
        for index, views in rounds.items()
    ]


def _prepare(args, digest):
    from demoparser2 import DemoParser
    from dataset.preprocessing.extract import extract_match_tables, read_demo, write_match_tables
    from dataset.utils import validate_prepared_match

    parser = DemoParser(str(args.demo))
    header = parser.parse_header()
    name = header.get("map_name") or ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or (header.get("addons") or "").strip():
        raise ValueError("A standard local CS2 map without workshop add-ons is required")
    source = read_demo(parser, header)
    source["demo_sha256"] = digest
    # Take the upstream plan before the training release filters. A failed
    # label check or a short round should not discard all ten camera views.
    settings = dict(tick_rate=64, death_tail_seconds=1.5)
    tables = extract_match_tables(parser, source, settings)
    clips = tables["clips"]
    rounds = _coverage(source["events"]["round_start"]["round"].nunique(),
                       {int(row["round_idx"]) for row in source["intervals"]}, clips.itertuples())
    report = dict(map=name, demo_sha256=digest, rounds=rounds, planned_views=len(clips), complete=False)
    _write(args.work / "coverage.json", report)
    if clips.empty:
        raise ValueError("No playable camera clips. Review coverage.json for missing rounds.")
    if not clips.pov_idx.between(0, 9).all() or not clips.player_slot.between(1, 255).all():
        raise ValueError("Expected at most ten distinct active POVs with valid player slots")
    if clips.duplicated(["round_idx", "pov_idx"]).any() or clips.duplicated(["round_idx", "player_slot"]).any():
        raise ValueError("Ambiguous camera identity in the demo's clip plan")
    keys = [f"r{row.round_idx:03d}_p{row.pov_idx:02d}" for row in clips.itertuples()]
    selection = dict(accepted=keys, rejected=[], policy="all planned POVs, training label QA not applied")
    metadata = dict(**settings, demo_sha256=digest, match_id=digest[:10], map=name,
                    planned_clips=len(keys), total_clips=len(keys), excluded_clips=0)
    match = write_match_tables(args.work, tables, {"clips": clips, "label_qa": selection}, metadata)
    validate_prepared_match(match, demo_sha256=digest)
    return match, report


def _render(args, match, config, report):
    from renderer.render import CS2DemoRenderer

    renderer = CS2DemoRenderer(config)
    root = args.work / "dataset/clips"
    plan = match / "clips.parquet"
    clips = renderer.get_player_clips(args.demo, plan)
    if len(clips) != report["planned_views"] or any(c.end_tick <= c.start_tick for c in clips):
        raise ValueError("Invalid clip plan. For very short clips use --fps 64.")
    captured = renderer.render_clips(clips, root)
    if len(captured) != len(clips):
        raise ValueError("Incomplete capture. Rerun the same command to resume.")
    required = ["rgb.mp4", "poses.parquet", "cameras.parquet"]
    if config.get("capture_depth"):
        required.append("depth.mkv")
    for clip, (path, item) in zip(clips, captured, strict=True):
        if (path != root / clip.clip_path or item.get("status") != "complete"
                or item.get("frames") != clip.to_dict()["frames"] or item.get("fps") != args.fps
                or not all((path / f).is_file() for f in required)):
            raise ValueError(f"Incomplete or inconsistent capture in {path}")
    metadata = [item for _, item in captured]
    renderer.generate_match_metadata(args.demo, root, plan, rendered_clips=metadata)
    report.update(captured_views=len(metadata), captured_frames=sum(item["frames"] for item in metadata))
    _write(args.work / "coverage.json", report)


def _assets(args, game, build, match, report):
    from dataset.annotations.assets.export import DEFAULT_EXPORTER, export_assets
    from dataset.annotations.assets.map_geometry import generate_map_geometry

    name = report["map"]
    destination = args.work / "dataset/annotations" / match.parent.name / match.name / "assets"
    mesh = destination / "maps" / f"{name}.mesh"
    if not destination.exists():
        # A local geometry path keeps the exporter out of the online map resolver.
        geometry = args.work / "map-geometry"
        version = build["client_version"]
        if not (geometry / str(version) / "manifest.json").is_file():
            generate_map_geometry(game, geometry, [name])
        settings = args.work / "asset-settings.json"
        _write(settings, dict(client_version=version, map_geometry=str(geometry)))
        export_assets(match, game, destination, config=settings, maps=[name],
                      exporter=DEFAULT_EXPORTER.resolve())
    manifest = json.loads((destination / "assets.json").read_text())
    if manifest["game_build"] != build or not (destination / "models.json").is_file() or not mesh.is_file():
        raise ValueError(f"Missing or incompatible assets in {destination}")
    return destination, mesh


def _capture_command(args, match, assets, mesh):
    command = [sys.executable, "-B", "-m", "framesift", "capture", str(match),
               "--assets", str(assets), "--mesh", str(mesh), "--out", str(args.out)]
    if args.rays:
        command.append("--rays")
    return command


def _worker(args):
    if Path.cwd() != args.renderer or sys.version_info[:2] != (3, 12):
        raise RuntimeError("Use the renderer's Python 3.12 environment")
    for package in ("PIL", "av", "moderngl", "pyarrow", "demoparser2", "awpy", "yaml"):
        if find_spec(package) is None:
            raise RuntimeError(f"Missing Python module {package} in the renderer environment. See DEMOS.md.")
    import yaml
    from dataset.annotations.assets.export import DEFAULT_EXPORTER, read_game_build
    from dataset.annotations.assets.tools import tool_paths

    required = ("Xorg", "xauth", "xdpyinfo", "nvidia-smi", "sudo", "docker", "dotnet", "readelf")
    missing = [tool for tool in required if not shutil.which(tool)]
    if missing:
        raise RuntimeError(f"Missing renderer prerequisites: {', '.join(missing)}")
    viewer, converter = tool_paths()
    for path in (viewer, converter / "scripts/process_geometry.py", DEFAULT_EXPORTER):
        if not path.is_file():
            raise FileNotFoundError(f"Prepare the upstream annotation tools first. Missing {path}")
    config = yaml.safe_load(Path("configs/renderer/render.yaml").read_text())
    config.update(containers=args.containers, capture_poses=True, capture_depth=args.depth)
    config["video"]["fps"] = args.fps
    steam = Path(os.environ.get("STEAM_ROOT", Path.home() / ".steam/debian-installation")).resolve()
    name = config["game"].get("install_name", "Counter-Strike Global Offensive")
    game = steam / "steamapps/common" / name / "game/csgo"
    build = read_game_build(game)
    _check_client_build(game, args.renderer)
    digest = _start_run(args, build, config)
    print("Preparing playable rounds and all available POVs", flush=True)
    match, report = _prepare(args, digest)
    print(f"Rendering {report['planned_views']} clips. See {args.work / 'coverage.json'}", flush=True)
    _render(args, match, config, report)
    print("Preparing local model and map assets", flush=True)
    assets, mesh = _assets(args, game, build, match, report)
    print("Analysing recorded frames", flush=True)
    subprocess.run(_capture_command(args, match, assets, mesh), check=True)
    report.update(complete=True, match=str(match), assets=str(assets), out=str(args.out))
    _write(args.work / "coverage.json", report)
    return 0


def main(argv=None):
    args = parse_args(argv)
    if not args.run:
        print(f"Plan only - {args.demo} at {args.fps} fps, all playable POVs, "
              f"{args.containers} container(s), rays {'on' if args.rays else 'off'}, "
              f"depth {'on' if args.depth else 'off'}.\n"
              f"Renderer {args.renderer}\nWork {args.work}\nOutput {args.out}\n"
              "Add --run on a prepared Linux x86-64 NVIDIA host to start local capture.")
        return 0
    try:
        _check_host(args)
        return _worker(args) if args.worker else _dispatch(args)
    except KeyboardInterrupt:
        return 130
    except (ImportError, OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"FrameSift demo: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
