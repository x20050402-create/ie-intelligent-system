import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID


MAX_UPLOAD_BYTES = 52_428_800
CHUNK_SIZE = 1024 * 1024


class UploadTooLarge(ValueError):
    pass


@dataclass(frozen=True)
class StoredBlob:
    path: str
    size: int
    sha256: str


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def store_blob(root: Path, file_id: UUID, version_id: UUID, source: BinaryIO) -> StoredBlob:
    path = root / str(file_id) / f"{version_id}.bin"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise ValueError("Invalid file storage directory")
    digest = hashlib.sha256()
    size = 0
    # Exclusive creation prevents overwriting an existing version, even on ID collision.
    output = path.open("xb")
    try:
        with output:
            while chunk := source.read(CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise UploadTooLarge
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        sync_directory(path.parent)
        sync_directory(root)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return StoredBlob(path.relative_to(root).as_posix(), size, digest.hexdigest())


def blob_path(root: Path, file_id: UUID, storage_path: str) -> Path:
    directory = root / str(file_id)
    path = root / storage_path
    if (
        path.parent != directory or path.suffix != ".bin"
        or directory.is_symlink() or path.is_symlink()
        or not is_uuid(path.stem)
    ):
        raise ValueError("Invalid version storage path")
    return path


def is_uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False
