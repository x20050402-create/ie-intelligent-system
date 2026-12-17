"""Run PostgreSQL integration tests with IE_TEST_POSTGRES=1 on a disposable PG16 + pgvector instance."""

import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import jwt
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from app.core.auth import PERMISSION_KEYS, require_permissions
from app.core.config import database_url
from app.core.errors import ApiError, register_error_handlers
from app.core.security import hash_password, issue_token, token_identity, verify_password
from app.db.models import AuditLog, PermissionChangeLog, User
from app.db.session import session_factory
from app.main import app
from app.modules.users.service import create_account, disable_account


BACKEND = Path(__file__).resolve().parents[1]
API = "/api/v1"
TEST_PASSWORD = "test-credential\N{LOCK}"
TEST_SECRET = uuid4().hex + uuid4().hex


class SecurityTest(unittest.TestCase):
    def test_argon2id(self):
        encoded = hash_password(TEST_PASSWORD)
        self.assertTrue(encoded.startswith("$argon2id$"))
        self.assertTrue(verify_password(TEST_PASSWORD, encoded))
        self.assertFalse(verify_password("wrong", encoded))
        self.assertNotEqual(encoded, hash_password(TEST_PASSWORD))

    @patch.dict(os.environ, {"JWT_SECRET": TEST_SECRET})
    def test_tokens_validate_type_signature_expiry_and_version_claim(self):
        user = User(id=uuid4(), token_version=2)
        access = issue_token(user, "access")
        self.assertEqual(token_identity(access, "access"), (user.id, 2))
        self.assertNotEqual(access, issue_token(user, "access"))

        now = datetime.now(timezone.utc)
        claims = {"sub": str(user.id), "token_version": 2, "type": "access", "iat": now, "exp": now}
        expired = jwt.encode(claims, TEST_SECRET, algorithm="HS256")
        claims["exp"] = now + timedelta(minutes=1)
        invalid_signature = jwt.encode(claims, uuid4().hex, algorithm="HS256")
        claims["token_version"] = True
        invalid_version = jwt.encode(claims, TEST_SECRET, algorithm="HS256")
        for token, kind in [(access, "refresh"), (expired, "access"), (invalid_signature, "access"), (invalid_version, "access")]:
            with self.subTest(kind=kind), self.assertRaises(ApiError) as error:
                token_identity(token, kind)
            self.assertEqual(error.exception.status_code, 401)


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires a disposable PG16 + pgvector instance")
class Task02PostgresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = "ie_task02_" + uuid4().hex
        control = create_engine(database_url().set(database="postgres"), isolation_level="AUTOCOMMIT")
        cls.addClassCleanup(control.dispose)
        with control.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{database}"')

        def drop_database():
            with control.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')

        cls.addClassCleanup(drop_database)
        cls.enterClassContext(patch.dict(os.environ, {"POSTGRES_DB": database, "JWT_SECRET": TEST_SECRET}))
        session_factory.cache_clear()
        cls.addClassCleanup(session_factory.cache_clear)
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "app" / "db" / "migrations"))
        command.upgrade(config, "head")
        result = cls.run_cli("-m", "app.modules.users.bootstrap", "--username", "bootstrap_admin", "--real-name", "测试管理员")
        if result.returncode:
            raise RuntimeError(result.stderr)

    @staticmethod
    def run_cli(*args):
        return subprocess.run(
            [sys.executable, *args], cwd=BACKEND, capture_output=True, text=True, check=False,
        )

    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.admin_id, self.admin_tokens = self.create_test_user(admin=True)

    def create_test_user(self, *, admin=False, needs_change=False):
        username = ("admin_" if admin else "member_") + uuid4().hex
        with session_factory().begin() as session:
            user, password = create_account(session, username=username, real_name="测试账号", is_admin=admin)
            if not needs_change:
                user.must_change_password = False
            user_id = user.id
        response = self.login(username, password)
        self.assertEqual(response.status_code, 200)
        return user_id, response.json()

    def login(self, username, password):
        return self.client.post(API + "/auth/login", json={"username": username, "password": password})

    def refresh(self, token):
        return self.client.post(API + "/auth/refresh", json={"refresh_token": token})

    @staticmethod
    def bearer(tokens):
        return {"Authorization": "Bearer " + tokens["access_token"]}

    def assert_invalidated(self, tokens):
        self.assertEqual(self.client.get(API + "/users", headers=self.bearer(tokens)).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 401)

    def test_bootstrap_and_four_member_accounts(self):
        duplicate_bootstrap = self.run_cli(
            "-m", "app.modules.users.bootstrap", "--username", "another_admin", "--real-name", "测试管理员",
        )
        self.assertEqual(duplicate_bootstrap.returncode, 1)
        with session_factory()() as session:
            bootstrap_admin = session.scalar(select(User).where(User.username == "bootstrap_admin"))
            self.assertTrue(bootstrap_admin.is_admin)
            self.assertTrue(bootstrap_admin.must_change_password)
        headers = self.bearer(self.admin_tokens)
        users = [self.admin_tokens["user"]["id"]]
        for index in range(4):
            username = f"pilot_{index}_{uuid4().hex}"
            payload = {"username": username, "real_name": f"测试成员 {index}"}
            created = self.client.post(API + "/users", headers=headers, json=payload)
            self.assertEqual(created.status_code, 201)
            body = created.json()
            users.append(body["id"])
            self.assertEqual(created.headers["Cache-Control"], "no-store")
            self.assertTrue(body["must_change_password"])
            self.assertFalse(body["is_admin"])
            self.assertEqual(set(body["permissions"]), set(PERMISSION_KEYS))
            self.assertEqual(
                {key for key, enabled in body["permissions"].items() if enabled},
                {"can_view_file", "can_download_file", "can_view_history", "can_query_ai"},
            )
            self.assertEqual(self.client.post(API + "/users", headers=headers, json=payload).status_code, 409)
            self.assertEqual(self.login(username, body["temporary_password"]).status_code, 200)
        accounts = self.client.get(API + "/users", headers=headers).json()
        pilot = [account for account in accounts if account["id"] in users]
        self.assertEqual(len(pilot), 5)
        self.assertEqual(sum(account["is_admin"] for account in pilot), 1)
        self.assertTrue(all("password_hash" not in account for account in accounts))

    def test_refresh_and_logout_allow_first_login_but_other_routes_do_not(self):
        user_id, tokens = self.create_test_user(admin=True, needs_change=True)
        headers = self.bearer(tokens)
        self.assertTrue(tokens["must_change_password"])
        for path in ["/users", "/audit-logs"]:
            self.assertEqual(self.client.get(API + path, headers=headers).json()["code"], "PASSWORD_CHANGE_REQUIRED")
        refreshed = self.refresh(tokens["refresh_token"])
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(refreshed.json()["access_token"], tokens["access_token"])
        self.assertEqual(self.refresh(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.client.post(API + "/auth/refresh").status_code, 401)
        refresh_as_bearer = self.bearer({"access_token": tokens["refresh_token"]})
        self.assertEqual(self.client.get(API + "/users", headers=refresh_as_bearer).status_code, 401)
        self.assertEqual(self.client.post(API + "/auth/logout", headers=headers).status_code, 204)
        self.assert_invalidated(tokens)
        with session_factory()() as session:
            self.assertIsNotNone(session.scalar(select(AuditLog.id).filter_by(user_id=user_id, action="LOGOUT")))

    def test_first_password_change_invalidates_token_pair(self):
        payload = {"username": "change_" + uuid4().hex, "real_name": "测试成员"}
        member = self.client.post(API + "/users", headers=self.bearer(self.admin_tokens), json=payload).json()
        current = member["temporary_password"]
        tokens = self.login(payload["username"], current).json()
        headers = self.bearer(tokens)
        response = self.client.post(
            API + "/auth/change-password", headers=headers,
            json={"current_password": "incorrect", "new_password": TEST_PASSWORD},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)
        response = self.client.post(
            API + "/auth/change-password", headers=headers,
            json={"current_password": current, "new_password": TEST_PASSWORD},
        )
        self.assertEqual(response.status_code, 204)
        self.assert_invalidated(tokens)
        self.assertEqual(self.login(payload["username"], current).status_code, 401)
        self.assertFalse(self.login(payload["username"], TEST_PASSWORD).json()["must_change_password"])

    def test_failed_logins_lock_for_fifteen_minutes_and_expired_lock_resets_count(self):
        user_id, tokens = self.create_test_user(admin=True)
        username = tokens["user"]["username"]
        started = datetime.now(timezone.utc)
        for _ in range(4):
            self.assertEqual(self.login(username, "wrong").status_code, 401)
        self.assertEqual(self.login(username, "wrong").json()["code"], "ACCOUNT_LOCKED")
        ended = datetime.now(timezone.utc)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 403)
        self.assertEqual(self.client.get(API + "/audit-logs", headers=self.bearer(tokens)).status_code, 403)
        with session_factory().begin() as session:
            user = session.get(User, user_id)
            self.assertEqual(user.failed_login_attempts, 5)
            self.assertLessEqual(started + timedelta(minutes=15), user.locked_until)
            self.assertLessEqual(user.locked_until, ended + timedelta(minutes=15))
            locks = list(session.scalars(select(AuditLog).filter_by(user_id=user_id, action="LOGIN_LOCKED")))
            self.assertEqual(len(locks), 1)
            user.locked_until = started - timedelta(seconds=1)
        self.assertEqual(self.login(username, "wrong").status_code, 401)
        with session_factory()() as session:
            self.assertEqual(session.get(User, user_id).failed_login_attempts, 1)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)

    def test_admin_reset_and_disable_invalidate_access_and_refresh(self):
        member_id, tokens = self.create_test_user()
        reset_path = f"{API}/users/{member_id}/reset-password"
        self.assertEqual(self.client.post(reset_path, headers=self.bearer(tokens)).status_code, 403)
        reset = self.client.post(reset_path, headers=self.bearer(self.admin_tokens))
        self.assertEqual(reset.status_code, 200)
        self.assert_invalidated(tokens)
        new_tokens = self.login(tokens["user"]["username"], reset.json()["temporary_password"]).json()
        self.assertTrue(new_tokens["must_change_password"])
        with session_factory().begin() as session:
            disable_account(session, member_id, actor_id=self.admin_id)
            disable_account(session, member_id, actor_id=self.admin_id)
            user = session.get(User, member_id)
            self.assertEqual(user.token_version, 3)
            current_version_token = issue_token(user, "refresh")
        self.assert_invalidated(new_tokens)
        self.assertEqual(self.refresh(current_version_token).json()["code"], "ACCOUNT_DISABLED")

    def test_same_access_token_cannot_logout_twice_concurrently(self):
        headers = self.bearer(self.admin_tokens)

        def logout():
            with TestClient(app) as client:
                return client.post(API + "/auth/logout", headers=headers).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _: logout(), range(2)))
        self.assertCountEqual(statuses, [204, 401])
        self.assert_invalidated(self.admin_tokens)

    def test_live_permission_checks_and_audit_pagination(self):
        member_id, tokens = self.create_test_user()
        member_headers = self.bearer(tokens)
        admin_headers = self.bearer(self.admin_tokens)
        permission_path = f"{API}/users/{member_id}/permissions"
        self.assertEqual(self.client.get(API + "/audit-logs", headers=member_headers).status_code, 403)
        self.assertEqual(self.client.get(API + "/users", headers=member_headers).status_code, 403)
        self.assertEqual(self.client.patch(permission_path, json={"can_upload_file": True}, headers=member_headers).status_code, 403)
        self.assertEqual(self.client.patch(permission_path, json={"can_upload_file": None}, headers=admin_headers).status_code, 422)

        test_app = FastAPI()
        register_error_handlers(test_app)

        @test_app.get("/file")
        def file_permission(user=Depends(require_permissions("can_view_file", "can_upload_file"))):
            return {"id": str(user.id)}

        with TestClient(test_app) as protected:
            self.assertEqual(protected.get("/file", headers=admin_headers).status_code, 200)
            self.assertEqual(protected.get("/file", headers=member_headers).status_code, 403)
            changed = self.client.patch(
                permission_path, json={"can_upload_file": True}, headers=admin_headers,
            )
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(protected.get("/file", headers=member_headers).status_code, 200)
            report = self.client.get(API + "/audit-logs", params={"action": "PERMISSIONS_CHANGED"}, headers=admin_headers)
            entry = next(item for item in report.json()["items"] if item["resource_id"] == str(member_id))
            self.assertEqual(entry["user_id"], str(self.admin_id))
            self.assertEqual(entry["detail"]["after_permissions"], changed.json())
            self.assertFalse(entry["detail"]["before_permissions"]["can_upload_file"])
            self.assertEqual(
                self.client.patch(permission_path, json={"can_upload_file": False}, headers=admin_headers).status_code, 200,
            )
            self.assertEqual(protected.get("/file", headers=member_headers).status_code, 403)

        with session_factory()() as session:
            changes = list(session.scalars(select(PermissionChangeLog).filter_by(target_user_id=member_id)))
            self.assertEqual(len(changes), 2)
            self.assertTrue(all(change.operator_id == self.admin_id for change in changes))
            granted = next(change for change in changes if change.after_permissions["can_upload_file"])
            self.assertEqual(granted.before_permissions, entry["detail"]["before_permissions"])
            self.assertEqual(granted.after_permissions, entry["detail"]["after_permissions"])
        pages = [
            self.client.get(
                API + "/audit-logs", headers=admin_headers,
                params={"page": page, "page_size": 1, "action": "PERMISSIONS_CHANGED"},
            ).json()
            for page in (1, 2)
        ]
        self.assertEqual(pages[0]["total"], pages[1]["total"])
        self.assertNotEqual(pages[0]["items"][0]["id"], pages[1]["items"][0]["id"])

    def test_cli_resets_admin_logs_action_and_rejects_member(self):
        script = str(BACKEND.parent / "deploy" / "scripts" / "reset_admin_pwd.py")
        member_id, member_tokens = self.create_test_user()
        rejected = self.run_cli(script, "--username", member_tokens["user"]["username"])
        self.assertEqual(rejected.returncode, 1)
        self.assertEqual(self.refresh(member_tokens["refresh_token"]).status_code, 200)

        username = self.admin_tokens["user"]["username"]
        result = self.run_cli(script, "--username", username)
        self.assertEqual(result.returncode, 0, result.stderr)
        password = result.stdout.strip().split("：", maxsplit=1)[1]
        self.assert_invalidated(self.admin_tokens)
        self.assertTrue(self.login(username, password).json()["must_change_password"])
        with session_factory()() as session:
            audit = session.scalar(select(AuditLog).filter_by(resource_id=self.admin_id, action="PASSWORD_RESET"))
            self.assertEqual(audit.detail, {"source": "cli"})
            self.assertIsNone(audit.user_id)
            self.assertEqual(session.get(User, self.admin_id).token_version, 2)
            self.assertIsNone(session.scalar(select(AuditLog.id).filter_by(resource_id=member_id, action="PASSWORD_RESET")))


if __name__ == "__main__":
    unittest.main()
