"""Coordinated PostgreSQL snapshot backups and restores."""

import logging
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy import Connection, Engine, insert, select, text, update

from app.db.models import BackupRecord, FileVersion
from app.modules.backup.bundle import (
    ACTIVE,
    BATCH_PATTERN,
    READY,
    batch_directory,
    copy_verified_blobs,
    file_digest,
    load_manifest,
    write_manifest,
)
from app.modules.files.blobs import sync_directory


logger = logging.getLogger(__name__)
BACKUP_LOCK = 626015


def version_manifest(connection: Connection) -> list[dict]:
    rows = connection.execute(select(
        FileVersion.file_id, FileVersion.id, FileVersion.storage_path,
        FileVersion.sha256_hash, FileVersion.file_size,
    ).order_by(FileVersion.id))
    return [
        dict(file_id=str(file_id), version_id=str(version_id), storage_path=path, sha256=sha256, file_size=size)
        for file_id, version_id, path, sha256, size in rows
    ]


def _pg_tool(tool: str, engine: Engine, *arguments: str) -> None:
    url = engine.url.set(drivername="postgresql")
    connection = conninfo_to_dict(url.render_as_string(hide_password=False))
    environment = os.environ.copy()
    if (password := connection.pop("password", None)) is not None:
        environment["PGPASSWORD"] = password
    subprocess.run(
        [tool, "--no-password", "--dbname=" + make_conninfo(**connection), *arguments],
        env=environment, check=True,
    )


def _separate_roots(storage: Path, backups: Path) -> None:
    if storage.is_relative_to(backups) or backups.is_relative_to(storage):
        raise ValueError("File storage and backup storage must use separate directories")


def _set_batch(connection: Connection, batch_id: str, statuses: tuple[str, ...], **values) -> None:
    result = connection.execute(update(BackupRecord).where(
        BackupRecord.batch_id == batch_id, BackupRecord.status.in_(statuses),
    ).values(**values))
    if result.rowcount != 1:
        raise RuntimeError("Backup batch status changed unexpectedly")


@contextmanager
def _operation_lock(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as connection:
        with connection.begin():
            locked = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": BACKUP_LOCK})
        if not locked:
            raise RuntimeError("A backup or restore is already running for this database")
        try:
            yield connection
        finally:
            if not connection.invalidated:
                try:
                    with connection.begin():
                        connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": BACKUP_LOCK})
                except Exception:
                    connection.invalidate()
                    logger.exception("Could not release backup advisory lock")


def create_backup(engine: Engine, storage: Path, backups: Path) -> str:
    storage, backups = storage.resolve(), backups.resolve()
    _separate_roots(storage, backups)
    started = datetime.now(timezone.utc)
    batch_id = f"{started:%Y%m%d_%H%M%S}_{uuid4().hex}"
    directory = batch_directory(backups, batch_id)
    dump, files = directory / "db.dump", directory / "files"
    pending_manifest, manifest_path = directory / ".manifest.json", directory / "manifest.json"

    with _operation_lock(engine) as writer:
        recorded = published = False
        try:
            with writer.begin():
                # A killed process releases its session lock and cannot finish updating its batch record.
                writer.execute(update(BackupRecord).where(
                    BackupRecord.status.in_(ACTIVE), BackupRecord.batch_id.op("~")(f"^{BATCH_PATTERN}$"),
                ).values(status="FAILED", error_message="Backup process was interrupted"))
                writer.execute(insert(BackupRecord).values(
                    batch_id=batch_id, snapshot_ts=started, backup_type="FULL", status="PREPARING",
                ))
                recorded = True

            directory.mkdir(mode=0o700, parents=True, exist_ok=False)
            files.mkdir()
            with engine.connect() as snapshot, snapshot.begin():
                snapshot.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                snapshot_id, snapshot_ts = snapshot.exec_driver_sql(
                    "SELECT pg_export_snapshot(), transaction_timestamp()"
                ).one()
                entries = version_manifest(snapshot)
                with writer.begin():
                    _set_batch(writer, batch_id, ("PREPARING",), status="RUNNING",
                               snapshot_ts=snapshot_ts, protection_manifest=entries)
                _pg_tool("pg_dump", engine, f"--snapshot={snapshot_id}", "-Fc", "-f", str(dump))

            dump_metadata = file_digest(dump)
            if dump_metadata["file_size"] == 0:
                raise ValueError("pg_dump produced an empty archive")
            with dump.open("rb") as archive:
                os.fsync(archive.fileno())
            size = dump_metadata["file_size"] + copy_verified_blobs(storage, files, entries)
            write_manifest(pending_manifest, {
                "format_version": 1, "batch_id": batch_id, "status": READY,
                "snapshot_ts": snapshot_ts.isoformat(), "completed_at": datetime.now(timezone.utc).isoformat(),
                "db_dump": dump_metadata, "file_versions": entries,
            })
            pending_manifest.rename(manifest_path)
            published = True
            sync_directory(directory)
            sync_directory(backups)
            with writer.begin():
                _set_batch(writer, batch_id, ("RUNNING",), status=READY, db_backup_path=str(dump),
                           files_backup_path=str(files), size_bytes=size)
        except BaseException as exc:
            if published:
                try:
                    manifest_path.unlink(missing_ok=True)
                    sync_directory(directory)
                except OSError:
                    logger.exception("Could not remove published manifest for backup %s", batch_id)
            if recorded:
                try:
                    # Use a fresh transaction, also when the writer lost its connection.
                    with engine.begin() as failure:
                        _set_batch(failure, batch_id, (*ACTIVE, READY), status="FAILED",
                                   error_message=f"{type(exc).__name__}: {exc}"[:2000])
                except Exception:
                    logger.exception("Could not record failure for backup %s", batch_id)
            raise
    return batch_id


def restore_backup(engine: Engine, storage: Path, backups: Path, batch_id: str) -> int:
    # The destination is a dedicated, offline database and a new or empty storage directory.
    if storage.is_symlink():
        raise ValueError("Invalid restore storage directory")
    storage, backups = storage.resolve(), backups.resolve()
    _separate_roots(storage, backups)
    directory = batch_directory(backups, batch_id)
    manifest = load_manifest(directory, batch_id)
    entries = manifest["file_versions"]
    if storage.exists() and (not storage.is_dir() or any(storage.iterdir())):
        raise ValueError("Restore requires a new or empty target storage directory")
    storage.parent.mkdir(parents=True, exist_ok=True)
    with (
        _operation_lock(engine) as connection,
        TemporaryDirectory(prefix=".ie-restore-", dir=storage.parent) as temporary,
    ):
        with connection.begin():
            populated = connection.scalar(text("""
                SELECT EXISTS (
                    SELECT FROM pg_catalog.pg_class AS relation
                    JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname !~ '^pg_' AND namespace.nspname <> 'information_schema'
                )
            """))
            if populated:
                raise ValueError("Restore requires a separate, empty target database")
        staged = Path(temporary) / "files"
        staged.mkdir()
        size = copy_verified_blobs(directory / "files", staged, entries)
        _pg_tool("pg_restore", engine, "--clean", "--if-exists", "--no-owner", "--single-transaction",
                 str(directory / "db.dump"))
        with connection.begin():
            if version_manifest(connection) != entries:
                raise ValueError("Restored file_versions do not match the batch manifest")
            # The exported snapshot contains the committed PREPARING row for this batch.
            # Release any other protection inherited from processes on the source database.
            _set_batch(connection, batch_id, ("PREPARING",), status=READY,
                       snapshot_ts=datetime.fromisoformat(manifest["snapshot_ts"]), protection_manifest=entries,
                       db_backup_path=str(directory / "db.dump"), files_backup_path=str(directory / "files"),
                       size_bytes=size + manifest["db_dump"]["file_size"])
            connection.execute(update(BackupRecord).where(
                BackupRecord.status.in_(ACTIVE),
            ).values(status="FAILED", error_message="Backup process belonged to the source database"))
            staged.rename(storage)
            sync_directory(storage.parent)
    return len(entries)
