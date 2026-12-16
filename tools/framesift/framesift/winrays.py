"""Offline checks for recorded Windows demo frames and matching Awpy maps."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
from urllib.request import urlopen
import zipfile

import numpy as np

from .raycast import _numbers


# Source: https://github.com/pnxenopoulos/awpy-data/releases/tag/2000952
# Pin downloads to the rendering installation's CS2 ClientVersion.
DEFAULT_VERSION = 2000952
_ARCHIVES = {
    2000952: (47_257_297, "1460297816a380a87ac11ef74fa844647ff9e70eb9110bf1cae7675e5706b827"),
}


def _check_mesh(path: Path) -> Path:
    with path.open("rb") as stream:
        header = stream.read(16)
    if len(header) != 16:
        raise ValueError(f"Truncated Awpy mesh {path}")
    kind, revision, vertices, faces = struct.unpack("<4sIII", header)
    if (kind != b"AWMH" or revision != 1 or not vertices or not faces
            or path.stat().st_size != 16 + 12 * (vertices + faces)):
        raise ValueError(f"Invalid Awpy geometry in {path}")
    return path


def _unpack_map(path: Path, version: int, allow_download: bool) -> Path | None:
    """Pin the archive, cache it once, and unpack only the requested flat member."""
    archive = path.parent.parent / "geometry.zip"
    if not archive.is_file() and not allow_download:
        return None
    if version not in _ARCHIVES:
        raise ValueError(f"No verified download for ClientVersion {version}. Supply a local .mesh file.")
    size, expected = _ARCHIVES[version]
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / archive.name
        source = archive
        if not archive.is_file():
            url = f"https://github.com/pnxenopoulos/awpy-data/releases/download/{version}/geometry.zip"
            with urlopen(url, timeout=90) as response, staged.open("wb") as out:
                while chunk := response.read(1 << 20):
                    if out.tell() + len(chunk) > size:
                        raise ValueError("Geometry download exceeds the expected size")
                    out.write(chunk)
            source = staged
        with source.open("rb") as stream:
            if source.stat().st_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Geometry archive failed SHA-256 verification for {version}")
        if source == staged:
            staged.replace(archive)
        candidate = Path(temp) / path.name
        with zipfile.ZipFile(archive) as package:
            if path.name not in package.namelist():
                return None
            with package.open(path.name) as entry, candidate.open("wb") as out:
                shutil.copyfileobj(entry, out)
        _check_mesh(candidate).replace(path)
    return path


def resolve_mesh(map_name: str, *, version: int = DEFAULT_VERSION, mesh: str | Path | None = None,
                 cache_dir: str | Path | None = None, allow_download: bool = False) -> Path | None:
    """Resolve an exact map name and client version. Missing local data returns None."""
    if (not isinstance(map_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", map_name)
            or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", map_name, re.IGNORECASE)):
        raise ValueError("Expected an unqualified map name such as de_mirage")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", str(version)):
        raise ValueError("ClientVersion must be a positive integer")
    version = int(version)
    filename = f"{map_name}.mesh"
    if mesh is not None:
        path = Path(mesh).expanduser()
        if path.name.casefold() != filename.casefold():
            raise ValueError(f"Expected a local file named {filename}, got {path.name}")
        if path.parent.name in {"geometry", "maps"} and path.parent.parent.name.isdecimal():
            if int(path.parent.parent.name) != version:
                raise ValueError(f"Mesh directory does not match ClientVersion {version}")
        return _check_mesh(path)
    cache = Path(cache_dir or os.environ.get("AWPY_DATA_DIR") or Path.home() / ".awpy").expanduser()
    path = cache / str(version) / "geometry" / filename
    if path.is_file():
        return _check_mesh(path)
    return _unpack_map(path, version, allow_download)


def _xyz(value, name: str) -> np.ndarray:
    point = _numbers(value, name)
    if point.shape != (3,):
        raise ValueError(f"{name} must be a single world xyz point")
    return point


def player_groups(player: dict) -> dict[str, list[list[float]]]:
    """Use only supplied world positions. Missing attachments stay absent."""
    groups = {}
    for name in ("eye", "origin"):
        if player.get(name) is not None:
            groups[name] = [_xyz(player[name], name).tolist()]
    attachments = player.get("attachments") or {}
    if not isinstance(attachments, dict):
        raise ValueError("Expected an object keyed by attachment name")
    for name, value in attachments.items():
        if not isinstance(name, str) or not name.strip() or name in {"eye", "origin"}:
            raise ValueError(f"Invalid or reserved attachment name {name!r}")
        if value is None:
            continue
        if isinstance(value, dict) and "position" in value:
            value = value["position"]
        if isinstance(value, dict) and all(key in value for key in "xyz"):
            value = [value[key] for key in "xyz"]
        groups[name] = [_xyz(value, name).tolist()]
    return groups


def obscured_by_smoke(eye, groups: dict, smokes) -> bool:
    """Conservative overlap test of recorded eye-to-point segments and smoke spheres."""
    if smokes is None or len(smokes) == 0:
        return False
    spheres = _numbers(smokes, "smokes")
    if spheres.ndim != 2 or spheres.shape[1] != 4 or (spheres[:, 3] <= 0).any():
        raise ValueError("Each smoke requires a world xyz centre and a positive radius")
    start = _xyz(eye, "eye")
    points = [sample for entries in groups.values() for sample in entries]
    if not points:
        return False
    endpoints = _numbers(points, "samples")
    if endpoints.ndim != 2 or endpoints.shape[1] != 3:
        raise ValueError("Expected a list of xyz points per group")
    directions = endpoints - start
    lengths_sq = (directions * directions).sum(axis=1)
    for sphere in spheres:
        offset = sphere[:3] - start
        t = np.divide(directions @ offset, lengths_sq, out=np.zeros_like(lengths_sq), where=lengths_sq > 0)
        delta = directions * np.clip(t, 0, 1)[:, None] - offset
        if np.any((delta * delta).sum(axis=1) <= sphere[3] ** 2):
            return True
    return False
