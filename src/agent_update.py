from __future__ import annotations

import hashlib
from io import BytesIO
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen
import zipfile


def _version_parts(value: str) -> tuple[int, ...]:
    parts = []
    for item in str(value).split("."):
        digits = "".join(character for character in item if character.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts)


def is_newer_version(candidate: str, current: str) -> bool:
    candidate_parts = _version_parts(candidate)
    current_parts = _version_parts(current)
    width = max(len(candidate_parts), len(current_parts))
    return candidate_parts + (0,) * (width - len(candidate_parts)) > current_parts + (0,) * (width - len(current_parts))


def _safe_extract(archive: zipfile.ZipFile, destination: Path) -> None:
    destination_root = destination.resolve()
    for item in archive.infolist():
        target = (destination / item.filename).resolve()
        if destination_root != target and destination_root not in target.parents:
            raise ValueError("agent package contains an unsafe path")
    archive.extractall(destination)


def apply_agent_package(package: bytes, expected_sha256: str, program_dir: str | Path) -> None:
    actual_sha256 = hashlib.sha256(package).hexdigest()
    if actual_sha256 != str(expected_sha256).lower():
        raise ValueError("agent package checksum mismatch")
    target = Path(program_dir)
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kid-pc-monitor-update-") as temporary:
        staging = Path(temporary)
        with zipfile.ZipFile(BytesIO(package)) as archive:
            _safe_extract(archive, staging)
        if not (staging / "src" / "version.py").exists():
            raise ValueError("agent package is missing src/version.py")
        prepared_root = Path(tempfile.mkdtemp(prefix=".kid-pc-monitor-new-", dir=target))
        backups = {}
        installed = []
        try:
            for name in ("src", "scripts"):
                shutil.copytree(staging / name, prepared_root / name)
            if (staging / "tzdata").exists():
                shutil.copytree(staging / "tzdata", prepared_root / "tzdata")
            requirements = staging / "requirements.txt"
            if requirements.exists():
                shutil.copy2(requirements, prepared_root / "requirements.txt")
            names = ["src", "scripts"] + (["tzdata"] if (prepared_root / "tzdata").exists() else [])
            for name in names:
                destination = target / name
                backup = target / f".{name}.previous"
                if backup.exists():
                    shutil.rmtree(backup)
                if destination.exists():
                    destination.rename(backup)
                    backups[name] = backup
                (prepared_root / name).rename(destination)
                installed.append(name)
            prepared_requirements = prepared_root / "requirements.txt"
            if prepared_requirements.exists():
                prepared_requirements.replace(target / "requirements.txt")
        except Exception:
            for name in reversed(installed):
                destination = target / name
                if destination.exists():
                    shutil.rmtree(destination)
            for name, backup in backups.items():
                if backup.exists():
                    backup.rename(target / name)
            raise
        finally:
            shutil.rmtree(prepared_root, ignore_errors=True)
            for backup in backups.values():
                shutil.rmtree(backup, ignore_errors=True)


def download_and_apply_update(manifest: dict, program_dir: str | Path, opener=urlopen) -> None:
    with opener(str(manifest["url"]), timeout=60) as response:
        package = response.read()
    apply_agent_package(package, str(manifest["sha256"]), program_dir)


def silent_update_handler(program_dir: str | Path, exit_process=os._exit):
    def apply_update(manifest: dict) -> None:
        download_and_apply_update(manifest, program_dir)
        exit_process(75)

    return apply_update
