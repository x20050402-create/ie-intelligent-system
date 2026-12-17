"""Run with IE_TEST_POSTGRES=1 against a disposable PG16 + pgvector server."""

import os
import unittest
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select

from app.core.security import issue_token
from app.db.models import ExcelDiffBatch, FileVersion, StyleOperation, StyleSheet, User, UserPermissions
from test_excel_parser import apply_shared_formula, put_operations, workbook_bytes
from test_task03 import FilePostgresTestCase


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires a disposable PG16 + pgvector instance")
class Task05PostgresTest(FilePostgresTestCase):
    def setUp(self):
        super().setUp()
        with self.sessions() as session:
            self.assertEqual(session.connection().dialect.server_version_info[0], 16)
        self.formal = workbook_bytes("车间", "车间 (10)", "车间初稿", populate=put_operations)
        self.plain = workbook_bytes("分析表", "系统修改记录")

    def xlsx_upload(self, content, *, name="test.xlsx", folder=None, **options):
        return self.api(
            "POST", "/files/upload", files={"file": (name, content)},
            data={"folder_id": folder or self.general, **options},
        )

    def xlsx_version(self, path, content, **options):
        return self.api(
            "POST", path + "/versions", files={"file": ("new.xlsx", content)},
            data={"change_summary": "修订", **options},
        )

    def xlsx_actor(self, permission):
        with self.sessions.begin() as session:
            user = User(username=f"only_{permission}", real_name="成员", password_hash="unused", must_change_password=False)
            session.add(user)
            session.flush()
            session.add(UserPermissions(user_id=user.id, **{permission: True}))
        return {"Authorization": "Bearer " + issue_token(user, "access")}

    def test_precheck_or_permissions_and_nested_folder_d3(self):
        def fill(sheet):
            sheet["D3"] = "other" if sheet.title == "车间 (10)" else " ab-6 "

        content = workbook_bytes("车间 (2)", "辅助", "车间 (10)", "车间初稿", populate=fill)
        style = self.check_status(self.api("POST", "/folders/styles", json={"style_code": "SS27 AB-6"}), 201)
        folder = self.check_status(self.api("POST", "/folders", json={
            "parent_id": style["children"][0]["id"], "name": "下级目录",
        }), 201)
        path = "/excel/precheck"
        payload = {"files": {"file": ("fixture.XLSX", content)}, "data": {"folder_id": folder["id"]}}
        self.check_status(self.client.post("/api/v1" + path, **payload), 401)
        self.check_status(self.api("POST", path, self.account(permissions=False), **payload), 403)
        self.check_status(self.api("POST", path, self.account(admin=True, change_password=True), **payload), 403)
        for permission in ("can_upload_file", "can_upload_version"):
            result = self.check_status(self.api("POST", path, self.xlsx_actor(permission), **payload), 200)
            self.assertTrue(result["has_candidates"])
            self.assertEqual(result["recommended_sheet_name"], "车间 (10)")
            self.assertEqual(result["expected_style_code"], "SS27 AB-6")
            self.assertEqual(result["warning"], result["candidates"][0]["warning"])
            self.assertIsNotNone(result["warning"])
            self.assertIsNone(result["candidates"][1]["warning"])
        result = self.check_status(self.api("POST", path, files={"file": ("bad.xlsx", b"broken")}), 200)
        self.assertEqual(result["parse_status"], "FAILED_MANUAL")
        self.assertIsNone(result["has_candidates"])
        result = self.check_status(self.api("POST", path, files={"file": ("plain.xlsx", self.plain)}), 200)
        self.assertFalse(result["has_candidates"])
        self.assertEqual(self.blob_files(), set())

    def test_formal_first_upload_new_version_and_legacy_restore(self):
        for options in ({}, {"confirm_plain_xlsx": "true"}, {"selected_sheet_name": "车间初稿"}):
            self.check_status(self.xlsx_upload(self.formal, **options), 400)
        self.assertEqual(self.blob_files(), set())

        first = self.check_status(self.xlsx_upload(self.formal, selected_sheet_name="车间"), 201)
        self.assertEqual(first["parse_status"], "SUCCESS")
        path = "/files/" + first["id"]
        first_id = first["current_version_id"]
        versions = path + "/versions"
        self.assertEqual(self.api("GET", versions).json()[0]["selected_sheet_name"], "车间")
        self.check_status(self.api("POST", path + "/checkout"), 200)
        self.check_status(self.xlsx_version(path, self.formal), 400)
        self.check_status(self.xlsx_version(path, self.formal, selected_sheet_name="missing"), 400)
        restore = versions + "/" + first_id + "/restore"
        self.check_status(self.api("POST", restore), 423)
        self.assertEqual(len(self.blob_files()), 1)
        new = self.check_status(self.xlsx_version(path, self.formal, selected_sheet_name="车间 (10)"), 201)
        self.assertEqual((new["version_num"], new["selected_sheet_name"]), (2, "车间 (10)"))
        restored = self.check_status(self.api("POST", restore, json={"selected_sheet_name": "车间 (10)"}), 201)
        self.assertEqual(restored["selected_sheet_name"], "车间")
        self.assertEqual(restored["sha256_hash"], sha256(self.formal).hexdigest())

        # Simulate the NULL sheet name written by M1 for this same immutable blob.
        with self.sessions.begin() as session:
            session.get(FileVersion, UUID(first_id)).selected_sheet_name = None
        self.check_status(self.api("POST", restore), 400)
        self.check_status(self.api("POST", restore, json={"selected_sheet_name": "车间初稿"}), 400)
        legacy = self.check_status(self.api("POST", restore, json={"selected_sheet_name": "车间 (10)"}), 201)
        self.assertEqual((legacy["version_num"], legacy["selected_sheet_name"]), (4, "车间 (10)"))
        self.assertEqual(legacy["based_on_version_id"], first_id)
        self.assertEqual(len(self.blob_files()), 2)

    def test_zero_candidates_require_confirmation_on_each_entry_point(self):
        self.check_status(self.xlsx_upload(self.plain), 400)
        self.check_status(self.xlsx_upload(self.plain, selected_sheet_name="车间", confirm_plain_xlsx="true"), 400)
        first = self.check_status(self.xlsx_upload(self.plain, confirm_plain_xlsx="true"), 201)
        path = "/files/" + first["id"]
        self.assertIsNone(self.api("GET", path + "/versions").json()[0]["selected_sheet_name"])
        self.check_status(self.api("POST", path + "/checkout"), 200)
        self.check_status(self.xlsx_version(path, self.plain), 400)
        second = self.check_status(self.xlsx_version(path, self.plain, confirm_plain_xlsx="true"), 201)
        self.assertIsNone(second["selected_sheet_name"])
        restore = path + "/versions/" + first["current_version_id"] + "/restore"
        self.check_status(self.api("POST", restore), 400)
        restored = self.check_status(self.api("POST", restore, json={"confirm_plain_xlsx": True}), 201)
        self.assertIsNone(restored["selected_sheet_name"])
        with self.sessions() as session:
            self.assertIsNone(session.scalar(select(ExcelDiffBatch.id).where(
                ExcelDiffBatch.file_id == UUID(first["id"]),
            )))

    def test_failed_parse_publishes_immutable_bytes_and_preserves_previous_sql_rows(self):
        broken = b"damaged ZIP"
        first_broken = self.check_status(self.xlsx_upload(broken, name="broken.xlsx"), 201)
        self.assertEqual(first_broken["parse_status"], "FAILED_MANUAL")

        first = self.check_status(self.xlsx_upload(self.formal, selected_sheet_name="车间"), 201)
        first_id = UUID(first["current_version_id"])
        file_id = UUID(first["id"])
        path = "/files/" + first["id"]
        with self.sessions() as session:
            sheet = session.scalar(select(StyleSheet).where(StyleSheet.file_id == file_id))
            self.assertIsNotNone(sheet)
            self.assertEqual(sheet.version_id, first_id)
            sheet_id = sheet.id

        malformed = apply_shared_formula(self.formal, 1, has_anchor=False)
        self.check_status(self.api("POST", path + "/checkout"), 200)
        failed = self.check_status(self.xlsx_version(path, malformed, selected_sheet_name="车间"), 201)
        self.assertEqual((failed["selected_sheet_name"], failed["parse_status"]), ("车间", "FAILED_MANUAL"))
        self.assertEqual(failed["sha256_hash"], sha256(malformed).hexdigest())
        content = self.api("GET", f'{path}/versions/{failed["id"]}/download')
        self.assertEqual(content.status_code, 200)
        self.assertEqual(content.content, malformed)
        restore = self.check_status(self.api("POST", f'{path}/versions/{failed["id"]}/restore'), 201)
        self.assertEqual(restore["parse_status"], "FAILED_MANUAL")
        self.assertEqual(len(self.blob_files()), 3)
        with self.sessions() as session:
            batch = session.scalar(select(ExcelDiffBatch).where(ExcelDiffBatch.to_version_id == UUID(failed["id"])))
            self.assertEqual((batch.parse_status, batch.from_version_id, batch.sheet_name),
                             ("FAILED_MANUAL", first_id, "车间"))
            self.assertEqual(session.get(StyleSheet, sheet_id).version_id, first_id)
            operation = session.scalar(select(StyleOperation).where(StyleOperation.style_sheet_id == sheet_id))
            self.assertEqual(operation.op_name, "装袖")
