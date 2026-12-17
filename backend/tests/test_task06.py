"""Run with IE_TEST_POSTGRES=1 against a disposable PostgreSQL 16 + pgvector server."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from uuid import UUID, uuid4

from openpyxl import load_workbook
from sqlalchemy import select

from app.core.security import issue_token
from app.db.models import ExcelDiffBatch, File, FileVersion, User, UserPermissions
from app.modules.excel.exporter import HEADERS, SHEET_NAME
from test_excel_parser import workbook_bytes
from test_task03 import FilePostgresTestCase


SELECTED = "车间"


def workshop(*, newer=False):
    def fill(sheet):
        if sheet.title != SELECTED:
            return
        sheet["E9"], sheet["I9"] = (4, 10) if newer else (3, 9)
        sheet["A13"], sheet["B13"], sheet["C13"] = (20 if newer else 2), "袖", "车缝"
        sheet["D13"], sheet["L13"] = "装袖", 1 if newer else 2
        sheet["A14"], sheet["B14"], sheet["C14"] = (10 if newer else 1), "领", "车缝"
        sheet["D14"] = "装领"
        sheet["A15"], sheet["D15"] = 3, "下摆" if newer else "备用工序1"
        sheet["K13"] = "=L13*8" if newer else "=L13*4"
        if newer:
            # Move a matched operation to verify that REJECT retains the old row index.
            sheet["A16"], sheet["B16"], sheet["C16"], sheet["D16"], sheet["L16"] = (
                sheet["A13"].value, sheet["B13"].value, sheet["C13"].value,
                sheet["D13"].value, sheet["L13"].value,
            )
            for column in ("A", "B", "C", "D", "L"):
                sheet[f"{column}13"] = None

    return workbook_bytes(SELECTED, "车间初稿", populate=fill)


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires a disposable PG16 + pgvector instance")
class Task06PostgresTest(FilePostgresTestCase):
    def setUp(self):
        super().setUp()
        with self.sessions() as session:
            self.assertEqual(session.connection().dialect.server_version_info[0], 16)
        self.original = workshop()
        self.revised = workshop(newer=True)
        self.first = self.check_status(self.api(
            "POST", "/files/upload", files={"file": ("工序.xlsx", self.original)},
            data={"folder_id": self.general, "selected_sheet_name": SELECTED},
        ), 201)
        self.path = "/files/" + self.first["id"]
        self.first_url = self.path + "/versions/" + self.first["current_version_id"]

    def new_version(self, content=None):
        self.check_status(self.api("POST", self.path + "/checkout"), 200)
        return self.check_status(self.api(
            "POST", self.path + "/versions", files={"file": ("工序.xlsx", self.revised if content is None else content)},
            data={"change_summary": "修改工序", "selected_sheet_name": SELECTED},
        ), 201)

    def version_url(self, version):
        return self.path + "/versions/" + version["id"]

    def diff(self, url, actor=None):
        return self.check_status(self.api("GET", url + "/diff", actor), 200)

    def actor(self, **permissions):
        with self.sessions.begin() as session:
            user = User(username=str(uuid4()), real_name="成员", password_hash="unused", must_change_password=False)
            session.add(user)
            session.flush()
            session.add(UserPermissions(user_id=user.id, **permissions))
        return {"Authorization": "Bearer " + issue_token(user, "access")}, str(user.id)

    def test_publish_restore_and_failed_parse(self):
        first = self.diff(self.first_url)
        self.assertEqual((first["batch"]["from_version_id"], first["items"]), (None, []))
        self.assertEqual(first["batch"]["workshop_gtm_after"], "3.0000")
        new = self.new_version()
        current = self.diff(self.version_url(new))
        batch = current["batch"]
        self.assertEqual((batch["from_version_id"], batch["to_version_id"]), (self.first["current_version_id"], new["id"]))
        self.assertEqual((batch["workshop_gtm_before"], batch["workshop_gtm_after"],
                          batch["total_gtm_before"], batch["total_gtm_after"]), (
            "3.0000", "4.0000", "9.0000", "10.0000",
        ))
        self.assertEqual(batch["needs_manual_confirm_count"], 2)
        self.assertEqual({(item["change_type"], item["field_name"]) for item in current["items"]}, {
            ("SUSPECT_OP_NO_CHANGE", "op_no"), ("ADD", "operation"), ("MODIFY", "sec_time"),
        })

        failed = self.new_version(b"bad workbook")
        failed_diff = self.diff(self.version_url(failed))
        self.assertEqual(failed_diff["batch"]["parse_status"], "FAILED_MANUAL")
        self.assertEqual(failed_diff["items"], [])
        restored = self.check_status(self.api("POST", self.first_url + "/restore"), 201)
        observed = self.diff(self.version_url(restored))
        self.assertEqual(observed["batch"]["from_version_id"], new["id"])
        self.assertEqual(observed["batch"]["workshop_gtm_after"], "3.0000")
        self.assertEqual(restored["sha256_hash"], self.check_status(self.api(
            "GET", self.path + "/versions"), 200)[-1]["sha256_hash"])
        self.assertEqual(len(self.blob_files()), 3)

    def test_patch_permissions_reason_reject_confirm_and_retry(self):
        url = self.version_url(self.new_version())
        suspects = {i["op_no"]: i for i in self.diff(url)["items"] if i["change_type"] == "SUSPECT_OP_NO_CHANGE"}
        rejected = "/excel/diff-items/" + suspects["20"]["id"]
        confirmed = "/excel/diff-items/" + suspects["10"]["id"]
        viewer, _ = self.actor()
        editor, editor_id = self.actor(can_upload_version=True)
        self.check_status(self.api("PATCH", rejected, viewer, json={"action": "REJECT"}), 403)
        self.check_status(self.api("PATCH", rejected, editor, json={}), 400)
        reason = self.check_status(self.api("PATCH", rejected, editor, json={"reason": "两道工序"}), 200)[0]
        self.assertEqual((reason["reason"], reason["updated_by"], reason["is_confirmed"]), ("两道工序", editor_id, False))
        self.assertIsNotNone(reason["updated_at"])
        pairs = self.check_status(self.api("PATCH", rejected, editor, json={"action": "REJECT"}), 200)
        self.assertEqual([(i["change_type"], i["row_index"], i["op_no"], i["reason"]) for i in pairs], [
            ("DELETE", 13, "2", "两道工序"), ("ADD", 16, "20", "两道工序"),
        ])
        self.assertEqual(self.diff(url)["batch"]["needs_manual_confirm_count"], 1)
        self.assertNotIn("MODIFY", {i["change_type"] for i in self.diff(url)["items"]})
        self.check_status(self.api("PATCH", rejected, editor, json={"action": "REJECT"}), 404)
        self.assertTrue(self.check_status(self.api("PATCH", confirmed, editor, json={"action": "CONFIRM"}), 200)[0]["is_confirmed"])
        self.check_status(self.api("PATCH", confirmed, editor, json={"action": "CONFIRM"}), 409)
        self.assertEqual(self.diff(url)["batch"]["needs_manual_confirm_count"], 0)

    def test_concurrent_decisions_keep_pending_count_consistent(self):
        url = self.version_url(self.new_version())
        item_ids = [i["id"] for i in self.diff(url)["items"] if i["change_type"] == "SUSPECT_OP_NO_CHANGE"]

        def resolve(item_id):
            return self.api("PATCH", "/excel/diff-items/" + item_id, json={"action": "CONFIRM"}).status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sorted(pool.map(resolve, [*item_ids, item_ids[0]])), [200, 200, 409])
        self.assertEqual(self.diff(url)["batch"]["needs_manual_confirm_count"], 0)

    def test_diff_and_export_permissions_recycle_bin_and_immutable_blob(self):
        url = self.version_url(self.new_version())
        version_id = UUID(url.rsplit("/", 1)[-1])
        with self.sessions() as session:
            blob = self.root / session.get(FileVersion, version_id).storage_path
        before = sha256(blob.read_bytes()).digest()
        download_url = url + "/export-with-changelog"
        diff_url = url + "/diff"
        history, _ = self.actor(can_view_file=False, can_view_history=True, can_download_file=False)
        view, _ = self.actor(can_view_file=True, can_view_history=False, can_download_file=False)
        download, _ = self.actor(can_view_file=False, can_view_history=False, can_download_file=True)
        for actor in (history, view, download):
            self.check_status(self.api("GET", diff_url, actor), 403)
        self.check_status(self.api("GET", download_url, view), 403)
        response = self.api("GET", download_url, download)
        self.assertEqual(response.status_code, 200)
        self.assertIn("filename*=UTF-8", response.headers["content-disposition"])
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        self.assertEqual((book[SHEET_NAME].sheet_state, tuple(c.value for c in book[SHEET_NAME][1])), ("hidden", HEADERS))
        self.assertEqual(book[SELECTED]["D15"].value, "下摆")
        self.assertEqual(book[SHEET_NAME].max_row, 5)
        with patch("app.modules.files.routes.export_changelog", side_effect=OSError("save failed")):
            error = self.check_status(self.api("GET", download_url), 500)
        self.assertEqual(error, {
            "code": "XLSX_EXPORT_FAILED", "message": "无法生成含系统修改记录的副本，请核对原始文件", "detail": None,
        })
        self.assertEqual(sha256(blob.read_bytes()).digest(), before)
        item_id = self.diff(url)["items"][0]["id"]
        self.check_status(self.api("DELETE", self.path), 204)
        self.check_status(self.api("GET", diff_url), 404)
        self.check_status(self.api("GET", download_url), 404)
        self.check_status(self.api("PATCH", "/excel/diff-items/" + item_id, json={"reason": "test"}), 404)

    def test_diff_database_failure_rolls_back_publication_and_cleans_new_blob(self):
        with patch("app.modules.files.service.record_version_diff", side_effect=RuntimeError("diff write error")):
            self.check_status(self.api(
                "POST", self.path + "/checkout",
            ), 200)
            self.check_status(self.api("POST", self.path + "/versions", files={"file": ("工序.xlsx", self.revised)},
                                       data={"change_summary": "修改工序", "selected_sheet_name": SELECTED}), 500)
            self.check_status(self.api("POST", self.path + "/cancel-checkout"), 200)
            self.check_status(self.api("POST", self.first_url + "/restore"), 500)
        with self.sessions() as session:
            file = session.get(File, UUID(self.first["id"]))
            self.assertEqual(file.current_version_num, 1)
            self.assertEqual(len(session.scalars(select(ExcelDiffBatch.id)).all()), 1)
        self.assertEqual(len(self.blob_files()), 1)
