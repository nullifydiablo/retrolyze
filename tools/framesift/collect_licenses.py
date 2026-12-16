"""Collect dependency notices for a local Windows build from a clean environment."""
from importlib import metadata
from pathlib import Path
import shutil
import sys


def write_notices(app: Path):
    destination = app / "Notices"
    destination.mkdir()
    packages = []
    for item in metadata.distributions():
        packages.append(f'{item.name} {item.version}')
        for entry in item.files or []:
            if not entry.name.lower().startswith(("license", "licence", "copying", "notice")):
                continue
            if not entry.parts[0].endswith(".dist-info") or ".." in entry.parts:
                continue
            source = Path(entry.locate())
            if source.is_file():
                target = destination / entry
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    (destination / "build-environment.txt").write_text("\n".join(sorted(packages)) + "\n", encoding="utf8")
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        shutil.copyfile(python, destination / "Python-LICENSE.txt")


if __name__ == "__main__":
    write_notices(Path(sys.argv[1]))
