import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from time import time
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import file_storage_dir
from app.db.models import BackupRecord, File, FileVersion
from app.modules.files.blobs import is_uuid, sync_directory


ORPHAN_AGE = timedelta(hours=24)


def lock_storage(session: Session, file_id: UUID, *, wait: bool = True) -> bool:
    # A per-directory transaction lock also covers first uploads, whose file row is still uncommitted.
    function = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
    result = session.scalar(
        text(f"SELECT {function}(hashtextextended(:file_id, 626006))"),
        {"file_id": str(file_id)},
    )
    return wait or bool(result)


@dataclass(frozen=True)
class BackupProtection:
    preparing: bool
    file_ids: set[str]
    paths: set[Path]

    def protects(self, file_id: UUID, path: Path) -> bool:
        return self.preparing or str(file_id) in self.file_ids or path in self.paths or any(
            protected.is_relative_to(path) for protected in self.paths
        )


def backup_protection(session: Session, root: Path) -> BackupProtection:
    # SHARE conflicts with backup INSERT/UPDATE, closing the race with PREPARING and RUNNING.
    session.execute(text("LOCK TABLE public.backup_records IN SHARE MODE"))
    rows = session.execute(
        select(BackupRecord.status, BackupRecord.protection_manifest)
        .where(BackupRecord.status.in_(("PREPARING", "RUNNING")))
    )
    file_ids: set[str] = set()
    paths: set[Path] = set()
    preparing = False
    for status, manifest in rows:
        if status == "PREPARING":
            preparing = True
            continue
        for entry in manifest:
            if entry.get("file_id"):
                file_ids.add(str(entry["file_id"]))
            if entry.get("storage_path"):
                paths.add((root / entry["storage_path"]).resolve())
    return BackupProtection(preparing, file_ids, paths)


def gc_orphan_blobs(session: Session, *, root: Path | None = None, now: float | None = None) -> int:
    """Clean old, unreferenced blobs and reconcile interrupted permanent deletions."""
    root = file_storage_dir() if root is None else root
    cutoff = (time() if now is None else now) - ORPHAN_AGE.total_seconds()
    removed = 0
    try:
        protection = backup_protection(session, root)
        for directory in root.iterdir() if root.is_dir() else ():
            if not directory.is_dir() or directory.is_symlink():
                continue
            if directory.name.startswith(".purge-") and is_uuid(directory.name.removeprefix(".purge-")):
                file_id = UUID(directory.name.removeprefix(".purge-"))
                original = root / str(file_id)
                if not lock_storage(session, file_id, wait=False):
                    continue
                if session.get(File, file_id) is None:
                    if not protection.protects(file_id, original):
                        shutil.rmtree(directory)
                elif not original.exists():
                    directory.rename(original)
                    sync_directory(root)
                continue
            if protection.preparing or not is_uuid(directory.name):
                continue
            file_id = UUID(directory.name)
            if not lock_storage(session, file_id, wait=False):
                continue
            # Check after acquiring the publisher's lock and use a fresh READ COMMITTED snapshot.
            for path in directory.glob("*.bin"):
                if not is_uuid(path.stem) or path.is_symlink() or not path.is_file() or path.stat().st_mtime >= cutoff:
                    continue
                relative = path.relative_to(root).as_posix()
                if protection.protects(file_id, path):
                    continue
                reference = session.scalar(select(FileVersion.id).where(
                    FileVersion.storage_path.in_((relative, str(path))),
                ).limit(1))
                if reference is None:
                    path.unlink()
                    removed += 1
        return removed
    finally:
        session.rollback()
