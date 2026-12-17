"""Run the PostgreSQL rehearsal with IE_TEST_POSTGRES=1 on disposable PG16 + pgvector."""

import json
import os
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

from app.modules.backup.bundle import READY, batch_directory, copy_verified_blobs, file_digest, load_manifest


class BackupBundleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.batch_id = "20261212_100000_" + uuid4().hex
        self.batch = self.root / self.batch_id
        self.files = self.batch / "files"
        file_id, version_id = str(uuid4()), str(uuid4())
        self.relative = f"{file_id}/{version_id}.bin"
        self.blob = self.files / self.relative
        self.blob.parent.mkdir(parents=True)
        self.blob.write_bytes(b"version content")
        self.entry = dict(file_id=file_id, version_id=version_id, storage_path=self.relative,
                          **file_digest(self.blob))
        self.dump = self.batch / "db.dump"
        self.dump.write_bytes(b"synthetic archive")
        now = datetime.now(timezone.utc).isoformat()
        self.manifest = dict(format_version=1, batch_id=self.batch_id, status=READY,
                             snapshot_ts=now, completed_at=now,
                             db_dump=file_digest(self.dump), file_versions=[self.entry])

    def publish_manifest(self):
        (self.batch / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_requires_published_ready_manifest_and_intact_dump(self):
        with self.assertRaisesRegex(ValueError, "no published manifest"):
            load_manifest(self.batch, self.batch_id)
        self.manifest["status"] = "RUNNING"
        self.publish_manifest()
        with self.assertRaisesRegex(ValueError, "READY_FOR_RESTORE"):
            load_manifest(self.batch, self.batch_id)
        self.manifest["status"] = READY
        self.publish_manifest()
        self.assertEqual(load_manifest(self.batch, self.batch_id), self.manifest)
        self.dump.write_bytes(b"synthetic archivE")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            load_manifest(self.batch, self.batch_id)

    def test_shared_blob_copied_once_and_verified(self):
        restored_version = dict(self.entry, version_id=str(uuid4()))
        entries = [self.entry, restored_version]
        destination = self.root / "copy"
        destination.mkdir()
        self.assertEqual(copy_verified_blobs(self.files, destination, entries), self.entry["file_size"])
        self.assertEqual(list(destination.rglob("*.bin")), [destination / self.relative])
        self.blob.write_bytes(b"version contenT")
        invalid = self.root / "invalid"
        invalid.mkdir()
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            copy_verified_blobs(self.files, invalid, entries)

    def test_rejects_unsafe_batch_and_version_paths(self):
        with self.assertRaisesRegex(ValueError, "Invalid backup batch ID"):
            batch_directory(self.root, "../outside")
        self.manifest["file_versions"] = [dict(self.entry, storage_path="/" + self.relative)]
        self.publish_manifest()
        with self.assertRaises(ValueError):
            load_manifest(self.batch, self.batch_id)
        self.manifest["file_versions"] = [self.entry]
        self.publish_manifest()
        external = self.root / "external.bin"
        self.blob.rename(external)
        self.blob.symlink_to(external)
        with self.assertRaises(ValueError):
            load_manifest(self.batch, self.batch_id)


if os.getenv("IE_TEST_POSTGRES") == "1":
    from sqlalchemy import create_engine, event, select, text
    from sqlalchemy.orm import Session

    from app.db.models import BackupRecord, File
    from app.modules.backup import service
    from app.modules.files.service import purge_expired_files
    from app.modules.files.storage import gc_orphan_blobs
    from test_task03 import FilePostgresTestCase

    class Task11PostgresTest(FilePostgresTestCase):
        def setUp(self):
            self.assertIsNotNone(shutil.which("pg_dump"), "pg_dump is required for the PG16 rehearsal")
            self.assertIsNotNone(shutil.which("pg_restore"), "pg_restore is required for the PG16 rehearsal")
            super().setUp()
            self.engine = self.sessions.kw["bind"]
            with self.engine.connect() as connection:
                version = int(connection.scalar(text("SHOW server_version_num")))
            self.assertEqual(version // 10000, 16)
            self.work = Path(self.enterContext(TemporaryDirectory()))
            self.backups = self.work / "backups"

        def target_database(self):
            target = "ie_task11_" + uuid4().hex
            control = create_engine(self.engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")
            self.addCleanup(control.dispose)
            with control.connect() as connection:
                connection.exec_driver_sql(f'CREATE DATABASE "{target}"')

            def drop_target():
                with control.connect() as connection:
                    connection.exec_driver_sql(f'DROP DATABASE "{target}" WITH (FORCE)')

            self.addCleanup(drop_target)
            engine = create_engine(self.engine.url.set(database=target))
            self.addCleanup(engine.dispose)
            return engine

        def recycle(self, filename, *, expired=False):
            record, path = self.file_fixture(filename)
            self.check_status(self.api("DELETE", path), 204)
            if expired:
                with self.sessions.begin() as session:
                    session.get(File, UUID(record["id"])).purge_after = datetime.now(timezone.utc) - timedelta(days=1)
            return record["id"]

        def permanent(self, file_id, expected):
            return self.check_status(self.api(
                "DELETE", f"/recycle-bin/{file_id}/permanent", json={"confirm": True},
            ), expected)

        def record(self):
            with self.sessions() as session:
                return session.scalars(select(BackupRecord).order_by(BackupRecord.created_at.desc())).first()

        def orphan(self):
            path = self.root / str(uuid4()) / f"{uuid4()}.bin"
            path.parent.mkdir()
            path.write_bytes(b"orphan")
            old = (datetime.now(timezone.utc) - timedelta(days=2)).timestamp()
            os.utime(path, (old, old))
            return path

        def test_snapshot_concurrent_deletes_and_same_batch_restore(self):
            active, path = self.file_fixture("live.txt")
            self.check_status(self.api("POST", path + "/versions/" + active["current_version_id"] + "/restore"), 201)
            administrator = self.recycle("recycled.txt")
            expired = self.recycle("expired.txt", expired=True)
            orphan = self.orphan()
            preparing, running, copying = Event(), Event(), Event()
            allow_snapshot, allow_dump, allow_copy = Event(), Event(), Event()
            pg_tool, copy_blobs = service._pg_tool, service.copy_verified_blobs

            def observe_snapshot(connection, cursor, statement, parameters, context, executemany):
                if "pg_export_snapshot()" in statement:
                    preparing.set()
                    self.assertTrue(allow_snapshot.wait(30), "snapshot was not released")

            def observe_dump(tool, engine, *arguments):
                self.assertEqual(tool, "pg_dump")
                self.assertTrue(arguments[0].startswith("--snapshot="))
                running.set()
                self.assertTrue(allow_dump.wait(30), "dump was not released")
                pg_tool(tool, engine, *arguments)

            def observe_copy(source, target, entries):
                copying.set()
                self.assertTrue(allow_copy.wait(30), "copy was not released")
                return copy_blobs(source, target, entries)

            event.listen(self.engine, "before_cursor_execute", observe_snapshot)
            self.addCleanup(event.remove, self.engine, "before_cursor_execute", observe_snapshot)
            with (
                ThreadPoolExecutor(max_workers=1) as executor,
                patch.object(service, "_pg_tool", side_effect=observe_dump),
                patch.object(service, "copy_verified_blobs", side_effect=observe_copy),
            ):
                future = executor.submit(service.create_backup, self.engine, self.root, self.backups)
                try:
                    self.assertTrue(preparing.wait(15), "backup did not enter PREPARING")
                    self.assertEqual(self.record().status, "PREPARING")
                    self.assertEqual(self.permanent(administrator, 409)["code"], "BACKUP_IN_PROGRESS")
                    with self.sessions() as session:
                        self.assertEqual(purge_expired_files(session), 0)
                        self.assertEqual(gc_orphan_blobs(session), 0)
                    self.assertTrue(orphan.is_file())

                    allow_snapshot.set()
                    self.assertTrue(running.wait(15), "backup did not enter RUNNING")
                    running_record = self.record()
                    self.assertEqual(running_record.status, "RUNNING")
                    entries = running_record.protection_manifest
                    self.assertEqual({row["file_id"] for row in entries}, {active["id"], administrator, expired})
                    self.assertEqual(len(entries), 4)
                    self.assertEqual(self.permanent(administrator, 409)["code"], "BACKUP_IN_PROGRESS")
                    late, _ = self.file_fixture("after-snapshot.txt")
                    unprotected = self.recycle("unprotected.txt", expired=True)
                    with self.sessions() as session:
                        self.assertEqual(purge_expired_files(session), 1)
                        self.assertIsNone(session.get(File, UUID(unprotected)))
                        self.assertEqual(gc_orphan_blobs(session), 1)
                    self.assertFalse(orphan.exists())

                    allow_dump.set()
                    self.assertTrue(copying.wait(30), "real pg_dump did not finish")
                    self.assertEqual(self.record().status, "RUNNING")
                    self.assertEqual(self.permanent(administrator, 409)["code"], "BACKUP_IN_PROGRESS")
                    with self.sessions() as session:
                        self.assertEqual(purge_expired_files(session), 0)
                    for entry in entries:
                        self.assertTrue((self.root / entry["storage_path"]).is_file())
                finally:
                    for gate in (allow_snapshot, allow_dump, allow_copy):
                        gate.set()
                batch_id = future.result(timeout=60)

            ready = self.record()
            self.assertEqual((ready.batch_id, ready.status), (batch_id, READY))
            self.assertEqual(load_manifest(self.backups / batch_id, batch_id)["file_versions"], entries)
            self.permanent(administrator, 204)
            with self.sessions() as session:
                self.assertEqual(purge_expired_files(session), 1)
                self.assertEqual(purge_expired_files(session), 0)
            self.assertFalse((self.root / administrator).exists())
            self.assertFalse((self.root / expired).exists())

            target = self.target_database()
            target_files = self.work / "restored"
            self.assertEqual(service.restore_backup(target, target_files, self.backups, batch_id), len(entries))
            with target.connect() as connection:
                self.assertEqual(service.version_manifest(connection), entries)
            with Session(target) as session:
                self.assertTrue(session.get(File, UUID(administrator)).is_deleted)
                self.assertTrue(session.get(File, UUID(expired)).is_deleted)
                self.assertFalse(session.get(File, UUID(active["id"])).is_deleted)
                self.assertIsNone(session.get(File, UUID(late["id"])))
                self.assertEqual(session.get(BackupRecord, ready.id).status, READY)
            self.assertEqual({p.relative_to(target_files).as_posix() for p in target_files.rglob("*.bin")},
                             {entry["storage_path"] for entry in entries})
            for entry in entries:
                self.assertEqual(file_digest(target_files / entry["storage_path"]),
                                 {key: entry[key] for key in ("file_size", "sha256")})

        def test_dump_error_releases_protection_and_allows_new_batch(self):
            expired = self.recycle("expired.txt", expired=True)
            with patch.object(service, "_pg_tool", side_effect=RuntimeError("dump interrupted")):
                with self.assertRaisesRegex(RuntimeError, "dump interrupted"):
                    service.create_backup(self.engine, self.root, self.backups)
            failed = self.record()
            self.assertEqual(failed.status, "FAILED")
            self.assertIn("dump interrupted", failed.error_message)
            self.assertFalse((self.backups / failed.batch_id / "manifest.json").exists())
            with self.sessions() as session:
                self.assertEqual(purge_expired_files(session), 1)
                self.assertIsNone(session.get(File, UUID(expired)))
            batch_id = service.create_backup(self.engine, self.root, self.backups)
            self.assertNotEqual(batch_id, failed.batch_id)
            self.assertEqual(self.record().status, READY)

        def test_corrupt_blob_aborts_before_target_database_is_modified(self):
            self.file_fixture()
            batch_id = service.create_backup(self.engine, self.root, self.backups)
            entry = self.record().protection_manifest[0]
            blob = self.backups / batch_id / "files" / entry["storage_path"]
            blob.write_bytes(b"corrupt!")
            target = self.target_database()
            target_files = self.work / "restored"
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                service.restore_backup(target, target_files, self.backups, batch_id)
            with target.connect() as connection:
                self.assertIsNone(connection.scalar(text("SELECT to_regclass('public.file_versions')")))
            self.assertFalse(target_files.exists())
else:
    @unittest.skip("set IE_TEST_POSTGRES=1 with disposable PG16 + pgvector and PG client tools")
    class Task11PostgresTest(unittest.TestCase):
        def test_pg16_rehearsal(self):
            pass
