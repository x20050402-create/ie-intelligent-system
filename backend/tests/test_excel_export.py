import unittest
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
from xml.parsers.expat import ExpatError
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import load_workbook

from app.modules.excel.exporter import HEADERS, SHEET_NAME, export_changelog
from app.modules.excel.parser import WorkbookReadError
from test_excel_diff import shared_workbook
from test_excel_parser import apply_shared_formula, put_operations, rewrite_workbook, workbook_bytes


class ExcelExportTest(unittest.TestCase):
    def setUp(self):
        self.uploader = uuid4()
        self.editor = uuid4()
        self.names = {self.uploader: "上传人", self.editor: "审核人"}
        self.diff = SimpleNamespace(
            batch=SimpleNamespace(sheet_name="车间", created_at=datetime(2026, 12, 12, tzinfo=timezone.utc)),
            items=[SimpleNamespace(
                row_index=13, field_name="sec_time", updated_at=None, updated_by=self.editor, op_no="1",
                op_name="装袖", change_type="MODIFY", old_value="=F13+G13", new_value="#REF!", reason="=2+2",
            )],
        )

    def export(self, original):
        with BytesIO(original) as source:
            digest = sha256(source.getvalue()).digest()
            result = export_changelog(source, self.diff, 2, self.names, self.uploader)
            self.assertEqual(sha256(source.getvalue()).digest(), digest)
            return result

    def test_append_preserves_part_bytes_and_cached_formulas(self):
        original = apply_shared_formula(workbook_bytes("车间", "分析表", populate=put_operations), 5)
        copy = self.export(original)
        indexes = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml"}
        with ZipFile(BytesIO(original)) as before, ZipFile(BytesIO(copy)) as after:
            self.assertIsNone(after.testzip())
            self.assertEqual(len(set(after.namelist()) - set(before.namelist())), 1)
            for name in set(before.namelist()) - indexes:
                self.assertEqual(before.read(name), after.read(name), name)

        book = load_workbook(BytesIO(copy))
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, ["车间", "分析表", SHEET_NAME])
        self.assertTrue(book["车间"].column_dimensions["L"].hidden)
        self.assertIn("D12:H12", book["车间"].merged_cells)
        self.assertEqual(book["车间"]["K14"].value, "=F14+G14")
        sheet = book[SHEET_NAME]
        self.assertEqual(sheet.sheet_state, "hidden")
        self.assertEqual(tuple(cell.value for cell in sheet[1]), HEADERS)
        self.assertEqual([cell.value for cell in sheet[2]], [
            "V2", "2026-12-12 08:00:00", "审核人", "车间", "L13", "1",
            "装袖", "工时（秒）", "修改", "=F13+G13", "#REF!", "=2+2",
        ])
        self.assertEqual([sheet[address].data_type for address in ("J2", "K2", "L2")], ["s", "s", "s"])
        with BytesIO(copy) as stream:
            cached = load_workbook(stream, read_only=True, data_only=True)
            self.assertEqual(cached["车间"]["K14"].value, 2.5)
            cached.close()

    def test_replace_existing_tab_and_keep_active_worksheet_visible(self):
        original = workbook_bytes(SHEET_NAME, "车间", populate=lambda sheet: setattr(sheet["A30"], "value", "旧记录"))
        copy = self.export(original)
        with ZipFile(BytesIO(original)) as before, ZipFile(BytesIO(copy)) as after:
            self.assertEqual(set(before.namelist()), set(after.namelist()))
            for name in set(before.namelist()) - {"xl/workbook.xml", "xl/worksheets/sheet1.xml"}:
                self.assertEqual(before.read(name), after.read(name), name)
        book = load_workbook(BytesIO(copy))
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, [SHEET_NAME, "车间"])
        self.assertEqual(book.active.title, "车间")
        self.assertEqual((book[SHEET_NAME].sheet_state, book[SHEET_NAME].max_row), ("hidden", 2))

    def test_replace_changelog_removes_stale_calc_chain_references(self):
        rels = "xl/_rels/workbook.xml.rels"
        types = "[Content_Types].xml"
        chain_path = "xl/calcChain.xml"
        original = workbook_bytes(SHEET_NAME, "车间")

        for other_formulas in (False, True):
            with self.subTest(other_formulas=other_formulas):
                fixture = BytesIO()
                with ZipFile(fixture, "w", ZIP_DEFLATED) as wrapped, ZipFile(BytesIO(original)) as package:
                    for name in package.namelist():
                        data = package.read(name)
                        if name == rels:
                            data = data.replace(b"</Relationships>", (
                                b'<Relationship Id="rIdChain" Target="calcChain.xml" Type="'
                                b'http://schemas.openxmlformats.org/officeDocument/2006/relationships/calcChain"/>'
                                b'</Relationships>'
                            ))
                        if name == types:
                            data = data.replace(b"</Types>", (
                                b'<Override PartName="/xl/calcChain.xml" '
                                b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml"/>'
                                b'</Types>'
                            ))
                        wrapped.writestr(name, data)
                    chain = (
                        b'<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                        b'<c r="A1" i="1"/><c r="B1"/>'
                    )
                    if other_formulas:
                        chain += b'<c r="C1" i="2"/><c r="D1"/>'
                    wrapped.writestr(chain_path, chain + b"</calcChain>")
                with ZipFile(BytesIO(self.export(fixture.getvalue()))) as copy:
                    if other_formulas:
                        chain = copy.read(chain_path)
                        self.assertNotIn(b'r="A1"', chain)
                        self.assertNotIn(b'r="B1"', chain)
                        self.assertIn(b'r="C1" i="2"', chain)
                        self.assertIn(b'r="D1"', chain)
                    else:
                        self.assertNotIn(chain_path, copy.namelist())
                        self.assertNotIn(b"calcChain", copy.read(rels))
                        self.assertNotIn(b"calcChain", copy.read(types))

    def test_empty_diff_and_damaged_source(self):
        self.diff.items = []
        self.diff.batch = None
        book = load_workbook(BytesIO(self.export(shared_workbook(3))))
        self.addCleanup(book.close)
        self.assertEqual(list(book[SHEET_NAME].values), [HEADERS])
        with self.assertRaises(WorkbookReadError):
            self.export(b"broken zip")
        source = rewrite_workbook(shared_workbook(3), "_rels/.rels", lambda _: b"invalid XML")
        with self.assertRaises(ExpatError):
            # Converted by the HTTP handler into a standard export error.
            self.export(source)
