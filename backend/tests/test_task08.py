"""Run with IE_TEST_POSTGRES=1 and POSTGRES_READONLY_PASSWORD on a disposable PG16 + pgvector cluster.

Use the password configured for the migration's ie_readonly login. The existing
file test fixture creates and drops a separate database for each test.
"""

import os
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import UUID

from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError

from app.core.errors import ApiError
from app.db.models import AuditLog, File, StyleOperation, StyleSheet, User, UserPermissions
from app.db.session import readonly_engine, readonly_transaction
from app.modules.sql_qa.service import query_workshop
from app.modules.sql_qa.sync import sync_workshop
from app.providers.stub import StubLLMProvider
from test_excel_parser import apply_shared_formula, put_operations, workbook_bytes
from test_task03 import FilePostgresTestCase


OPS = "v_active_style_operations"
SHEETS = "v_active_style_sheets"


def operations(part, count):
    def fill(sheet):
        for index in range(count):
            row = index + 13
            sheet[f"A{row}"], sheet[f"B{row}"], sheet[f"D{row}"] = index + 1, part, "合成工序"
            sheet[f"L{row}"] = index + 1

    return workbook_bytes("车间", populate=fill)


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires disposable PG16 + pgvector")
class Task08PostgresTest(FilePostgresTestCase):
    def setUp(self):
        super().setUp()
        with self.sessions() as session:
            self.assertEqual(session.connection().dialect.server_version_info[0], 16)
        readonly_engine.cache_clear()
        self.addCleanup(readonly_engine.cache_clear)
        self.addCleanup(readonly_engine().dispose)

    def upload_workshop(self, filename, content, folder=None):
        return self.check_status(self.api(
            "POST", "/files/upload", files={"file": (filename, content)},
            data={"folder_id": folder or self.general, "selected_sheet_name": "车间"},
        ), 201)

    def publish_workshop(self, file_id, content, *, ordinary=False):
        url = f"/files/{file_id}"
        self.check_status(self.api("POST", url + "/checkout"), 200)
        options = {"confirm_plain_xlsx": "true"} if ordinary else {"selected_sheet_name": "车间"}
        return self.check_status(self.api(
            "POST", url + "/versions", files={"file": ("工序.xlsx", content)},
            data={"change_summary": "合成版本", **options},
        ), 201)

    def query(self, sql):
        with self.sessions.begin() as session:
            user = session.scalar(select(User).where(User.is_admin))
            return query_workshop(session, user, "合成问题", provider=StubLLMProvider(sql), local_only=True)

    def effective_sheet(self, file_id):
        with self.sessions() as session:
            sheet = session.scalar(select(StyleSheet).where(StyleSheet.file_id == UUID(file_id)))
            rows = session.scalars(select(StyleOperation).where(
                StyleOperation.style_sheet_id == sheet.id,
            ).order_by(StyleOperation.row_index)).all() if sheet else []
        return sheet, rows

    def test_publish_restore_replace_and_clear_operations(self):
        folder = self.check_status(self.api("POST", "/folders/styles", json={"style_code": "SS27_AB-6"}), 201)
        workbook = workbook_bytes("车间", populate=put_operations)
        first = self.upload_workshop("工序.xlsx", apply_shared_formula(workbook, 2), folder["id"])
        file_id = first["id"]
        sheet, rows = self.effective_sheet(file_id)
        self.assertEqual(str(sheet.version_id), first["current_version_id"])
        self.assertEqual((sheet.style_folder_code, sheet.customer_style_code, sheet.workshop_gtm), (
            "SS27_AB-6", "ab-6", Decimal("12.1250"),
        ))
        self.assertEqual([(row.row_index, row.op_no) for row in rows], [(13, "10"), (17, "X-01")])
        self.assertEqual((rows[0].std_time, rows[0].sec_time, rows[0].adj_4), (
            Decimal("2.5000"), Decimal("15.2500"), "d",
        ))

        next_version = self.publish_workshop(file_id, operations("袖", 1))
        self.assertEqual(next_version["parse_status"], "SUCCESS")
        current, rows = self.effective_sheet(file_id)
        self.assertEqual((current.id, str(current.version_id), len(rows)), (sheet.id, next_version["id"], 1))

        def overflow(sheet):
            sheet["A13"], sheet["D13"], sheet["L13"] = 1, "合成工序", 10**8

        for content in (b"invalid workbook", workbook_bytes("车间", populate=overflow)):
            failed = self.publish_workshop(file_id, content)
            self.assertEqual(failed["parse_status"], "FAILED_MANUAL")
            effective, rows = self.effective_sheet(file_id)
            self.assertEqual((str(effective.version_id), effective.updated_at, len(rows)), (
                next_version["id"], current.updated_at, 1,
            ))
        fallback = self.query(f"SELECT op_name FROM {OPS}")
        self.assertEqual(str(fallback.sql_rows[0]["version_id"]), next_version["id"])

        ordinary = self.publish_workshop(file_id, workbook_bytes("普通工作表"), ordinary=True)
        self.assertIsNone(ordinary["selected_sheet_name"])
        self.assertEqual(self.effective_sheet(file_id), (None, []))
        self.assertEqual(self.query(f"SELECT op_name FROM {OPS}").sql_rows, [])

        restored = self.check_status(self.api(
            "POST", f"/files/{file_id}/versions/{first['current_version_id']}/restore",
        ), 201)
        rebuilt, rows = self.effective_sheet(file_id)
        self.assertEqual((str(rebuilt.version_id), rebuilt.version_num, len(rows)), (
            restored["id"], restored["version_num"], 2,
        ))
        self.check_status(self.api(
            "POST", f"/files/{file_id}/versions/{ordinary['id']}/restore", json={"confirm_plain_xlsx": True},
        ), 201)
        self.assertEqual(self.effective_sheet(file_id), (None, []))

    def test_sync_failure_rolls_back_version_and_new_blob(self):
        first = self.upload_workshop("工序.xlsx", operations("袖", 1))
        file_id = first["id"]
        url = f"/files/{file_id}"
        self.check_status(self.api("POST", url + "/checkout"), 200)
        before = self.blob_files()

        # Fail after the real sync has changed both SQL tables.
        def fail_after_sync(*args):
            sync_workshop(*args)
            raise RuntimeError("synthetic publish failure")

        with patch("app.modules.files.service.sync_workshop", side_effect=fail_after_sync):
            self.check_status(self.api(
                "POST", url + "/versions", files={"file": ("工序.xlsx", operations("领", 2))},
                data={"change_summary": "修改工序", "selected_sheet_name": "车间"},
            ), 500)
        with self.sessions() as session:
            file = session.get(File, UUID(file_id))
            self.assertEqual(str(file.current_version_id), first["current_version_id"])
            self.assertIsNotNone(file.lock_user_id)
        sheet, rows = self.effective_sheet(file_id)
        self.assertEqual((str(sheet.version_id), [row.part_name for row in rows]), (
            first["current_version_id"], ["袖"],
        ))
        self.assertEqual(self.blob_files(), before)

    def test_limited_results_grouped_and_global_lineage(self):
        a = self.upload_workshop("a.xlsx", operations("A", 205))
        b = self.upload_workshop("b.xlsx", operations("B", 2))
        c = self.upload_workshop("c.xlsx", operations("C", 1))
        deleted = self.upload_workshop("deleted.xlsx", operations("A", 3))
        self.check_status(self.api("DELETE", f"/files/{deleted['id']}"), 204)
        plain = self.query(f"SELECT op_name FROM {OPS} WHERE part_name = 'A' ORDER BY row_index LIMIT 300")
        self.assertEqual(len(plain.sql_rows), 200)
        self.assertEqual(plain.sql_rows[0], {
            "op_name": "合成工序", "file_id": UUID(a["id"]), "version_id": UUID(a["current_version_id"]),
            "style_folder_code": "", "filename": "a.xlsx", "version_num": 1, "row_index": 13, "op_no": "1",
        })
        self.assertEqual([str(s.file_id) for s in plain.sql_sources], [a["id"]])
        limited = self.query(
            f"SELECT o.part_name, COUNT(*) AS n FROM {OPS} o JOIN {SHEETS} s "
            "ON o.style_sheet_id = s.style_sheet_id GROUP BY o.part_name "
            "HAVING COUNT(*) > 1 ORDER BY n DESC LIMIT 1"
        )
        self.assertEqual(limited.sql_rows, [{"part_name": "A", "n": 205}])
        self.assertEqual([str(s.file_id) for s in limited.sql_sources], [a["id"]])
        second = self.query(
            f"SELECT part_name, COUNT(*) AS n FROM {OPS} GROUP BY part_name "
            "HAVING COUNT(*) > 1 ORDER BY n DESC LIMIT 1 OFFSET 1"
        )
        self.assertEqual(second.sql_rows, [{"part_name": "B", "n": 2}])
        self.assertEqual([str(s.file_id) for s in second.sql_sources], [b["id"]])
        global_result = self.query(
            f"SELECT COUNT(*) AS n FROM {OPS} WHERE part_name IN ('A', 'B') HAVING COUNT(*) > 2"
        )
        self.assertEqual(global_result.sql_rows, [{"n": 207}])
        self.assertEqual({str(s.file_id) for s in global_result.sql_sources}, {a["id"], b["id"]})
        excluded = self.query(f"SELECT COUNT(*) AS n FROM {OPS} WHERE part_name = 'C' HAVING COUNT(*) > 2")
        self.assertEqual((excluded.sql_rows, excluded.sql_sources), ([], []))
        self.assertNotIn(c["id"], {str(s.file_id) for s in limited.sql_sources})

    def test_main_and_lineage_use_one_snapshot_for_rows_and_groups(self):
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                file = self.upload_workshop(f"snapshot-{grouped}.xlsx", operations("快照", 2))
                published = []

                def publish_before_sources(conn, cursor, sql, params, context, many):
                    if "WHERE file_id = ANY" not in sql:
                        return
                    published.append(self.publish_workshop(file["id"], operations("快照", 3)))

                with event_context(readonly_engine(), publish_before_sources):
                    condition = f"FROM {OPS} WHERE filename = 'snapshot-{grouped}.xlsx'"
                    sql = (
                        f"SELECT part_name, COUNT(*) AS n {condition} GROUP BY part_name HAVING COUNT(*) > 1 LIMIT 1"
                        if grouped else f"SELECT op_name {condition}"
                    )
                    result = self.query(sql)
                self.assertEqual(len(published), 1)
                self.assertEqual([str(s.version_id) for s in result.sql_sources], [file["current_version_id"]])
                if grouped:
                    self.assertEqual(result.sql_rows, [{"part_name": "快照", "n": 2}])
                else:
                    self.assertEqual({str(row["version_id"]) for row in result.sql_rows}, {file["current_version_id"]})
                self.assertEqual(str(self.effective_sheet(file["id"])[0].version_id), published[0]["id"])

    def test_account_permissions_and_independent_readonly_database_role(self):
        self.upload_workshop("工序.xlsx", operations("袖", 1))
        with self.sessions.begin() as session:
            user = session.scalar(select(User).where(User.is_admin.is_(False)).limit(1))
            permissions = session.get(UserPermissions, user.id)
            provider = Mock(spec=StubLLMProvider)
            for ai, view in ((True, False), (False, True)):
                permissions.can_query_ai, permissions.can_view_file = ai, view
                with self.assertRaises(ApiError) as error:
                    query_workshop(session, user, "合成问题", provider=provider)
                self.assertEqual(error.exception.status_code, 403)
                provider.chat_completion.assert_not_called()
        with readonly_transaction() as connection:
            self.assertEqual(connection.scalar(text("SELECT current_user")), "ie_readonly")
            self.assertEqual(connection.scalar(text("SHOW transaction_isolation")), "repeatable read")
            self.assertEqual(connection.scalar(text("SHOW transaction_read_only")), "on")
            self.assertEqual(connection.scalar(text("SHOW statement_timeout")), "5s")
            self.assertEqual(connection.scalar(text(f"SELECT COUNT(*) FROM public.{OPS}")), 1)
        for sql in (
            "SELECT id FROM public.users", "SELECT id FROM public.files", "SELECT id FROM public.style_sheets",
            "DELETE FROM public.style_sheets WHERE FALSE", "UPDATE public.style_sheets SET version_num = 1 WHERE FALSE",
            "INSERT INTO public.style_sheets DEFAULT VALUES", "DROP TABLE public.style_sheets",
        ):
            with self.subTest(sql=sql), self.assertRaises(DBAPIError), readonly_transaction() as connection:
                connection.exec_driver_sql(sql)
        self.query(f"SELECT COUNT(*) AS n FROM {OPS}")
        with self.sessions() as session:
            audit = session.scalar(select(AuditLog).where(AuditLog.action == "NL2SQL_QUERY"))
            self.assertEqual(audit.detail, {"row_count": 1, "source_count": 1})


@contextmanager
def event_context(engine, callback):
    event.listen(engine, "before_cursor_execute", callback)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", callback)
