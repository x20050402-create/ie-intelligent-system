"""Requires a disposable PG16 + pgvector server when IE_TEST_POSTGRES=1."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, literal, select, text
from sqlalchemy.orm import Session

from app.core.config import database_url
from app.core.security import issue_token
from app.db.models import AuditLog, BackupRecord, File, FileVersion, User, UserPermissions
from app.db.session import session_factory
from app.main import app
from app.modules.files.blobs import MAX_UPLOAD_BYTES
from app.modules.files.service import purge_expired_files
from app.modules.files.storage import gc_orphan_blobs, lock_storage


API = "/api/v1"
BACKEND = Path(__file__).resolve().parents[1]


class FilePostgresTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        database = "ie_task03_" + uuid4().hex
        control = create_engine(database_url().set(database="postgres"), isolation_level="AUTOCOMMIT")
        self.addCleanup(control.dispose)
        with control.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{database}"')

        def drop_db():
            with control.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')

        self.addCleanup(drop_db)
        self.enterContext(patch.dict(os.environ, {
            "POSTGRES_DB": database, "JWT_SECRET": uuid4().hex + uuid4().hex,
            "FILE_STORAGE_DIR": str(self.root),
        }))
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "app" / "db" / "migrations"))
        command.upgrade(config, "head")
        session_factory.cache_clear()
        self.sessions = session_factory()
        self.addCleanup(session_factory.cache_clear)
        self.addCleanup(self.sessions.kw["bind"].dispose)
        self.client = self.enterContext(TestClient(app, raise_server_exceptions=False))
        self.admin = self.account(admin=True)
        self.member = self.account()
        self.other = self.account()
        tree = self.api("GET", "/folders/tree").json()
        self.root_id = tree["id"]
        self.general = tree["children"][0]["id"]

    def account(self, *, admin=False, permissions=True, change_password=False):
        with self.sessions.begin() as session:
            user = User(
                username=str(uuid4()), real_name="管理员" if admin else "成员",
                password_hash="unused-with-issued-test-token", is_admin=admin, must_change_password=change_password,
            )
            session.add(user)
            session.flush()
            if not admin:
                session.add(UserPermissions(
                    user_id=user.id, can_create_folder=permissions, can_upload_file=permissions,
                    can_upload_version=permissions, can_delete_file=permissions, can_rename_move=permissions,
                    can_restore_version=permissions,
                ))
        return {"Authorization": "Bearer " + issue_token(user, "access")}

    def api(self, method, path, actor=None, **kwargs):
        return self.client.request(method, API + path, headers=actor or self.admin, **kwargs)

    def check_status(self, response, expected):
        self.assertEqual(response.status_code, expected, response.text[:500])
        return response.json() if response.content else None

    def upload(self, filename="pattern.txt", content=b"original", **kwargs):
        return self.api("POST", "/files/upload", data={"folder_id": kwargs.pop("folder", self.general)},
                        files={"file": (filename, content)}, **kwargs)

    def publish(self, path, content, actor=None):
        return self.api("POST", path + "/versions", actor, data={"change_summary": "修订"},
                        files={"file": ("pattern.txt", content)})

    def file_fixture(self, filename="pattern.txt"):
        record = self.check_status(self.upload(filename), 201)
        return record, "/files/" + record["id"]

    def blob_files(self):
        return set(self.root.rglob("*.bin"))


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires a disposable PG16 + pgvector instance")
class Task03PostgresTest(FilePostgresTestCase):
    def test_folders_search_and_dynamic_gates(self):
        path = "/folders/tree"
        self.assertEqual(self.client.get(API + path).status_code, 401)
        self.check_status(self.api("GET", path, self.account(admin=True, change_password=True)), 403)
        tree = self.check_status(self.api("GET", path), 200)
        self.assertEqual(tree["name"], "IE共享资料")
        general = tree["children"][0]
        self.assertEqual(general["name"], "通用IE资料")
        self.assertEqual({node["name"] for node in general["children"]}, {"SOP", "IE标准", "培训资料"})
        self.check_status(self.api("POST", "/folders", json={"parent_id": tree["id"], "name": "随意目录"}), 400)
        self.check_status(self.api("POST", "/folders/styles", json={"style_code": "bad/slash"}), 400)
        style = {"style_code": "ss27 abc-6"}
        self.check_status(self.api("POST", "/folders/styles", self.account(permissions=False), json=style), 403)
        created = self.check_status(self.api("POST", "/folders/styles", self.member, json=style), 201)
        self.assertEqual((created["name"], created["style_code"]), ("SS27 ABC-6", "SS27 ABC-6"))
        self.assertEqual({node["name"] for node in created["children"]}, {"工序表", "工艺单", "其他资料"})
        self.check_status(self.api("POST", "/folders/styles", json={"style_code": "SS27 ABC-6"}), 409)
        # Flexible factory style codes + auto uppercase + rename & delete empty/non-empty checks + /auth/me sync
        cn_style = self.check_status(self.api("POST", "/folders/styles", self.member, json={"style_code": "秋冬 2026翻单-1"}), 201)
        renamed_style = self.check_status(self.api("PATCH", "/folders/" + cn_style["id"], json={"name": "brand-a s5 001"}), 200)
        self.assertEqual((renamed_style["name"], renamed_style["style_code"]), ("BRAND-A S5 001", "BRAND-A S5 001"))
        self.check_status(self.api("DELETE", "/folders/" + cn_style["id"]), 204)
        self.check_status(self.api("DELETE", "/folders/" + tree["id"]), 400)
        me_data = self.check_status(self.api("GET", "/auth/me", self.member), 200)
        self.assertTrue(me_data["permissions"]["can_create_folder"])
        parent = created["children"][0]["id"]
        payload = {"parent_id": parent, "name": "补充资料"}
        nested = self.check_status(self.api("POST", "/folders", self.member, json=payload), 201)
        self.check_status(self.api("POST", "/folders", json=payload), 409)
        record = self.check_status(self.upload("IE_样表.txt", folder=nested["id"]), 201)
        # Clicking style root folder lists all files in its descendant subfolders
        style_files = self.check_status(self.api("GET", "/files", params={"folder_id": created["id"]}), 200)
        self.assertEqual([item["id"] for item in style_files], [record["id"]])
        # Verify non-empty style folder deletion removes files cleanly
        disposable_style = self.check_status(self.api("POST", "/folders/styles", self.member, json={"style_code": "SS27 999999"}), 201)
        self.check_status(self.upload("temp.txt", folder=disposable_style["children"][0]["id"]), 201)
        self.check_status(self.api("DELETE", "/folders/" + disposable_style["id"]), 204)
        version_url = "/files/" + record["id"] + "/versions"
        versions = self.check_status(self.api("GET", version_url), 200)
        self.assertIsNone(versions[0]["selected_sheet_name"])
        self.check_status(self.upload("IE_样表.txt", folder=nested["id"]), 409)
        for q in ("ie_样", "abc-6"):
            results = self.check_status(self.api("GET", "/files", params={"q": q}), 200)
            self.assertEqual([result["id"] for result in results], [record["id"]])
        self.assertEqual(self.api("GET", "/files", params={"q": "%"}).json(), [])
        self.assertEqual(self.api("GET", "/files", params={"folder_id": self.general}).json(), [])
        moved = self.check_status(self.api("PATCH", "/files/" + record["id"],
                                          json={"folder_id": self.general, "filename": "new.txt"}), 200)
        self.assertEqual((moved["folder_id"], moved["extension"]), (self.general, "txt"))

    def test_upload_boundaries_for_first_and_new_versions(self):
        exact = b"x" * MAX_UPLOAD_BYTES
        over = exact + b"x"
        self.check_status(self.upload("large.txt", over), 413)
        self.assertEqual(self.blob_files(), set())
        record = self.check_status(self.upload("large.txt", exact), 201)
        path = "/files/" + record["id"]
        self.check_status(self.api("POST", path + "/checkout", self.member), 200)
        self.check_status(self.publish(path, over, self.member), 413)
        self.assertEqual(len(self.blob_files()), 1)
        version = self.check_status(self.publish(path, exact, self.member), 201)
        self.assertEqual(version["version_num"], 2)
        self.assertEqual(version["file_size"], MAX_UPLOAD_BYTES)
        self.assertEqual(version["based_on_version_id"], record["current_version_id"])
        self.assertEqual(len(self.blob_files()), 2)

    def test_concurrent_checkout_and_lock_gates(self):
        record, path = self.file_fixture()
        restore = path + "/versions/" + record["current_version_id"] + "/restore"
        start = Barrier(2)

        def checkout(actor):
            start.wait(timeout=5)
            return self.api("POST", path + "/checkout", actor)

        actors = [self.member, self.other]
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(checkout, actors))
        self.assertEqual(sorted(result.status_code for result in outcomes), [200, 423])
        owner = actors[0] if outcomes[0].status_code == 200 else actors[1]
        old_lock = datetime.now(timezone.utc) - timedelta(days=100)
        with self.sessions.begin() as session:
            session.get(File, UUID(record["id"])).locked_at = old_lock
        for actor in (owner, self.admin):
            for method, url, kwargs in (
                ("PATCH", path, {"json": {"filename": "other.txt"}}),
                ("PATCH", path, {"json": {"folder_id": self.root_id}}),
                ("DELETE", path, {}),
                ("POST", restore, {}),
                ("POST", path + "/checkout", {}),
            ):
                with self.subTest(method=method, url=url):
                    error = self.check_status(self.api(method, url, actor, **kwargs), 423)
                    self.assertEqual(error["detail"]["lock_user_name"], "成员")
                    self.assertEqual(datetime.fromisoformat(error["detail"]["locked_at"]), old_lock)
        self.check_status(self.publish(path, b"admin", self.admin), 423)
        self.check_status(self.api("POST", path + "/cancel-checkout", self.admin), 423)
        self.check_status(self.api("POST", path + "/force-unlock", owner, json={"reason": "test"}), 403)
        self.check_status(self.api("POST", path + "/cancel-checkout", owner), 200)
        self.check_status(self.api("POST", path + "/checkout", owner), 200)
        self.check_status(self.api("POST", path + "/force-unlock", json={"reason": "交接"}), 200)
        download = path + "/versions/" + record["current_version_id"] + "/download"
        self.assertEqual(self.api("GET", download, self.other).content, b"original")

    def test_recycle_visibility_collision_and_inclusive_deadline(self):
        record, path = self.file_fixture()
        version = record["current_version_id"]
        recycle = "/recycle-bin/" + record["id"]
        self.check_status(self.api("DELETE", path, self.member), 204)
        entry = self.api("GET", "/recycle-bin", self.member).json()[0]
        deadline = datetime.fromisoformat(entry["purge_after"])
        self.assertEqual(deadline - datetime.fromisoformat(entry["deleted_at"]), timedelta(days=30))
        for method, suffix, kwargs in (
            ("GET", "/versions", {}), ("GET", f"/versions/{version}/download", {}),
            ("POST", f"/versions/{version}/restore", {}), ("POST", "/checkout", {}),
            ("POST", "/cancel-checkout", {}), ("POST", "/force-unlock", {"json": {"reason": "test"}}),
            ("PATCH", "", {"json": {"filename": "new.txt"}}), ("DELETE", "", {}),
        ):
            self.check_status(self.api(method, path + suffix, **kwargs), 404)
        self.check_status(self.publish(path, b"new"), 404)
        self.assertEqual(self.api("GET", "/files").json(), [])
        _, replacement = self.file_fixture()
        self.check_status(self.api("POST", recycle + "/restore", self.member), 409)
        self.check_status(self.api("PATCH", replacement, json={"filename": "renamed.txt"}), 200)
        with patch.object(func, "clock_timestamp", return_value=literal(deadline)):
            self.check_status(self.api("POST", recycle + "/restore", self.member), 200)
        self.check_status(self.api("DELETE", path), 204)
        with self.sessions.begin() as session:
            session.get(File, UUID(record["id"])).purge_after = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.check_status(self.api("POST", recycle + "/restore"), 410)
        self.assertNotIn(record["id"], [entry["id"] for entry in self.api("GET", "/recycle-bin").json()])
        with self.sessions() as session:
            self.assertEqual(purge_expired_files(session), 1)
            self.assertEqual(purge_expired_files(session), 0)
            self.assertIsNotNone(session.scalar(select(AuditLog).where(AuditLog.action == "AUTO_PURGE")))

    def test_purge_confirmation_backup_and_rollback(self):
        record, path = self.file_fixture("document.pdf")
        file_id = UUID(record["id"])
        self.check_status(self.api("DELETE", path), 204)
        permanent = "/recycle-bin/" + record["id"] + "/permanent"
        self.check_status(self.api("DELETE", permanent, self.member, json={"confirm": True}), 403)
        for body in ({}, {"confirm": False}):
            self.check_status(self.api("DELETE", permanent, json=body), 400)
        self.check_status(self.api("DELETE", permanent, json={"confirm": "true"}), 422)
        self.check_status(self.api("DELETE", permanent), 400)

        backup_id = self.backup("PREPARING")
        self.check_status(self.api("DELETE", permanent, json={"confirm": True}), 409)
        with self.sessions.begin() as session:
            backup = session.get(BackupRecord, backup_id)
            backup.status = "RUNNING"
            backup.protection_manifest = [{"storage_path": str(next(iter(self.blob_files())))}]
        self.check_status(self.api("DELETE", permanent, json={"confirm": True}), 409)
        with self.sessions.begin() as session:
            session.get(BackupRecord, backup_id).status = "READY_FOR_RESTORE"
        with patch.object(Session, "commit", side_effect=RuntimeError("simulated failed commit")):
            self.check_status(self.api("DELETE", permanent, json={"confirm": True}), 500)
        self.assertTrue((self.root / str(file_id)).is_dir())
        self.assertFalse((self.root / f".purge-{file_id}").exists())
        self.check_status(self.api("DELETE", permanent, json={"confirm": True}), 204)
        self.assertEqual(self.blob_files(), set())
        with self.sessions() as session:
            self.assertIsNone(session.get(File, file_id))
            self.assertIsNone(session.scalar(select(FileVersion).where(FileVersion.file_id == file_id)))
            self.assertEqual(session.scalar(text("SELECT count(*) FROM public.rag_documents")), 0)
            self.assertEqual(session.scalar(text("SELECT count(*) FROM public.async_jobs")), 0)
            self.assertIsNotNone(session.scalar(select(AuditLog).where(
                AuditLog.resource_id == file_id, AuditLog.action == "PERMANENT_DELETE",
            )))

    def test_publish_rollback_and_restore_reuses_immutable_blob(self):
        with patch.object(Session, "commit", side_effect=RuntimeError("simulated failed commit")):
            self.check_status(self.upload(), 500)
        self.assertEqual(self.blob_files(), set())
        record, path = self.file_fixture()
        initial = self.blob_files()
        initial_id = record["current_version_id"]
        self.check_status(self.api("POST", path + "/checkout", self.member), 200)
        with patch.object(Session, "commit", side_effect=RuntimeError("simulated failed commit")):
            self.check_status(self.publish(path, b"next", self.member), 500)
        self.assertEqual(self.blob_files(), initial)
        self.check_status(self.publish(path, b"next", self.member), 201)
        stored = self.blob_files()
        restore = path + "/versions/" + initial_id + "/restore"
        with patch.object(Session, "commit", side_effect=RuntimeError("simulated failed commit")):
            self.check_status(self.api("POST", restore), 500)
        self.assertEqual(self.blob_files(), stored)
        restored = self.check_status(self.api("POST", restore), 201)
        self.assertEqual((restored["version_num"], restored["based_on_version_id"]), (3, initial_id))
        self.assertEqual(restored["change_summary"], "由 V1 恢复")
        self.assertEqual(self.blob_files(), stored)
        link = path + "/versions/" + restored["id"] + "/download"
        self.assertEqual(self.api("GET", link).content, b"original")

    def backup(self, status):
        with self.sessions.begin() as session:
            backup = BackupRecord(batch_id="test", snapshot_ts=datetime.now(timezone.utc),
                                  backup_type="FULL", status=status)
            session.add(backup)
            session.flush()
            return backup.id

    def test_gc_age_backup_references_and_publisher_lock(self):
        record, _ = self.file_fixture()
        referenced = next(iter(self.blob_files()))
        file_id = uuid4()
        directory = self.root / str(file_id)
        directory.mkdir()
        young, exact, old, protected = [directory / f"{uuid4()}.bin" for _ in range(4)]
        now = int(datetime.now(timezone.utc).timestamp())
        for file, seconds in ((young, 10), (exact, 86_400), (old, 86_401), (protected, 86_401), (referenced, 86_401)):
            if not file.exists():
                file.write_bytes(b"synthetic")
            os.utime(file, (now - seconds, now - seconds))
        backup_id = self.backup("PREPARING")
        with self.sessions() as session:
            self.assertEqual(gc_orphan_blobs(session, now=now), 0)
        with self.sessions.begin() as session:
            backup = session.get(BackupRecord, backup_id)
            backup.status = "RUNNING"
            backup.protection_manifest = [{"storage_path": protected.relative_to(self.root).as_posix()}]
        with self.sessions.begin() as publisher, self.sessions() as session:
            lock_storage(publisher, file_id)
            self.assertEqual(gc_orphan_blobs(session, now=now), 0)
        with self.sessions() as session:
            self.assertEqual(gc_orphan_blobs(session, now=now), 1)
        self.assertEqual(self.blob_files(), {young, exact, protected, referenced})
        # An interrupted DB rollback must move the directory back to its live name.
        staged = self.root / (".purge-" + record["id"])
        referenced.parent.rename(staged)
        with self.sessions() as session:
            gc_orphan_blobs(session, now=now)
        self.assertTrue(referenced.exists())
        self.assertFalse(staged.exists())
