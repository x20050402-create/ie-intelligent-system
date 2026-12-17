"""Read, write and verify a self-contained backup batch."""

import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from uuid import UUID

from app.modules.files.blobs import blob_path, is_uuid, sync_directory


READY = "READY_FOR_RESTORE"
ACTIVE = ("PREPARING", "RUNNING")
BATCH_PATTERN = r"[0-9]{8}_[0-9]{6}_[0-9a-f]{32}"
DIGEST_PATTERN = r"[0-9a-f]{64}"


def batch_directory(root: Path, batch_id: str) -> Path:
    if not re.fullmatch(BATCH_PATTERN, batch_id):
        raise ValueError("Invalid backup batch ID")
    directory = root / batch_id
    if directory.is_symlink():
        raise ValueError("Invalid backup batch directory")
    return directory


def unique_blobs(root: Path, entries: list[dict]) -> dict[str, dict]:
    if root.is_symlink() or not isinstance(entries, list):
        raise ValueError("Invalid backup file manifest")
    blobs = {}
    versions = set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"file_id", "version_id", "storage_path", "sha256", "file_size"}:
            raise ValueError("Invalid backup file entry")
        file_id, version_id, path, digest = (entry[key] for key in ("file_id", "version_id", "storage_path", "sha256"))
        if (
            not all(isinstance(value, str) for value in (file_id, version_id, path, digest))
            or not is_uuid(file_id) or not is_uuid(version_id) or version_id in versions
            or not re.fullmatch(DIGEST_PATTERN, digest)
            or type(entry["file_size"]) is not int or entry["file_size"] < 0
        ):
            raise ValueError("Invalid backup version metadata")
        if blob_path(root, UUID(file_id), path).relative_to(root).as_posix() != path:
            raise ValueError("Invalid backup storage path")
        if path in blobs:
            previous = blobs[path]
            if (digest, entry["file_size"]) != (previous["sha256"], previous["file_size"]):
                raise ValueError("Conflicting backup metadata for a shared blob")
        blobs[path] = entry
        versions.add(version_id)
    return blobs


def file_digest(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or invalid backup file: {path.name}")
    with path.open("rb") as source:
        return {"sha256": hashlib.file_digest(source, "sha256").hexdigest(),
                "file_size": os.fstat(source.fileno()).st_size}


def verify_file(path: Path, expected: dict) -> None:
    if file_digest(path) != {"sha256": expected["sha256"], "file_size": expected["file_size"]}:
        raise ValueError(f"Backup file size or SHA-256 mismatch: {path.name}")


def copy_verified_blobs(source: Path, target: Path, entries: list[dict]) -> int:
    blobs = unique_blobs(source, entries)
    size = 0
    for relative, entry in blobs.items():
        origin = source / relative
        if not origin.is_file():
            raise ValueError(f"Missing backup file: {relative}")
        destination = target / relative
        destination.parent.mkdir(exist_ok=True)
        with origin.open("rb") as reader, destination.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        verify_file(destination, entry)
        size += entry["file_size"]
    for directory in {target / Path(path).parent for path in blobs}:
        sync_directory(directory)
    sync_directory(target)
    return size


def write_manifest(path: Path, manifest: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(manifest, output, ensure_ascii=False, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())


def load_manifest(directory: Path, batch_id: str) -> dict:
    path = directory / "manifest.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Backup batch has no published manifest")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(manifest, dict) or type(manifest.get("format_version")) is not int
        or manifest["format_version"] != 1
        or manifest.get("batch_id") != batch_id or manifest.get("status") != READY
    ):
        raise ValueError("Backup batch is not READY_FOR_RESTORE or the manifest does not match")
    for key in ("snapshot_ts", "completed_at"):
        value = manifest.get(key)
        if not isinstance(value, str) or datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError(f"Missing or invalid backup timestamp: {key}")
    dump = manifest.get("db_dump")
    if (
        not isinstance(dump, dict) or not isinstance(dump.get("sha256"), str)
        or not re.fullmatch(DIGEST_PATTERN, dump["sha256"])
        or type(dump.get("file_size")) is not int or dump["file_size"] <= 0
    ):
        raise ValueError("Invalid database dump metadata")
    verify_file(directory / "db.dump", dump)
    files = directory / "files"
    if not files.is_dir():
        raise ValueError("Missing batch files directory")
    unique_blobs(files, manifest.get("file_versions"))
    return manifest
