"""Export visible enemy crops for all POVs in an offline match."""

import argparse
import json
from pathlib import Path
import sys

from .export import export, manifest_frames
from .raycast import AwpyScene, TriangleScene


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, prog="framesift")
    commands = parser.add_subparsers(dest="command", required=True)
    files = commands.add_parser("images", help="Read a JSONL list of aligned images and instance masks")
    files.add_argument("manifest", type=Path)
    geometry = files.add_mutually_exclusive_group()
    geometry.add_argument("--triangles", type=Path, help="Check points against a small triangle JSON file")
    geometry.add_argument("--mesh", type=Path, help="Check points against an Awpy map")
    capture = commands.add_parser("capture", help="Process all POVs in a rendered CounterStrike-Dataset match")
    capture.add_argument("match_dir", type=Path)
    capture.add_argument("--assets", type=Path, required=True, help="Folder containing models.json")
    capture.add_argument("--mesh", type=Path, required=True, help="Matching map mesh")
    capture.add_argument("--rays", action="store_true", help="Also report per-joint map visibility")
    capture.add_argument("--stride", type=int, default=1, help="Keep every Nth recorded frame, default 1")
    for command in (files, capture):
        command.add_argument("--out", type=Path, required=True, help="New or empty output folder")
    args = parser.parse_args(argv)
    try:
        scene = None
        if args.command == "images":
            if args.mesh:
                scene = AwpyScene(args.mesh)
            elif args.triangles:
                scene = TriangleScene(json.loads(args.triangles.read_text(encoding="utf-8-sig")))
            frames = manifest_frames(args.manifest)
        else:
            if args.stride < 1:
                parser.error("--stride must be positive")
            from .capture import iter_frames
            if args.rays:
                scene = AwpyScene(args.mesh)
            frames = iter_frames(args.match_dir, args.assets, args.mesh, stride=args.stride)
        print(json.dumps(export(frames, args.out, scene), indent=2))
    except (OSError, RuntimeError, ValueError, ImportError, KeyError, TypeError) as exc:
        print(f"framesift: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
