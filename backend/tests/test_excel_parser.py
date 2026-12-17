import unittest
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook

from app.modules.excel.parser import WorkbookReadError, checked_workbook, parse_workshop
from app.modules.excel.precheck import precheck_workbook


XML = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
SHEET = "xl/worksheets/sheet1.xml"


def workbook_bytes(*names, populate=None):
    book = Workbook()
    book.remove(book.active)
    for name in names:
        sheet = book.create_sheet(name)
        if populate:
            populate(sheet)
    with BytesIO() as output:
        book.save(output)
        return output.getvalue()


def rewrite_workbook(content, name, rewrite):
    with BytesIO() as output:
        with ZipFile(BytesIO(content)) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
            for item in source.namelist():
                data = source.read(item)
                target.writestr(item, rewrite(data) if item == name else data)
        return output.getvalue()


def apply_shared_formula(content, index, *, has_anchor=True, formula="F13+G13"):
    def rewrite(data):
        root = ET.fromstring(data)
        for address in ("K13", "K14"):
            cell = root.find(f".//{XML}c[@r='{address}']")
            expression = cell.find(f"{XML}f")
            expression.set("t", "shared")
            expression.set("si", str(index))
            if address == "K13" and has_anchor:
                expression.text = formula
                expression.set("ref", "K13:K14")
            else:
                expression.text = None
            cell.find(f"{XML}v").text = "2.5"
        root.find(f".//{XML}c[@r='E9']").find(f"{XML}v").text = "12.125"
        return ET.tostring(root, encoding="utf-8")

    return rewrite_workbook(content, SHEET, rewrite)


def put_operations(sheet):
    for coordinate, value in {
        "D3": " ab-6 ", "F3": "客户", "I3": "款式", "A4": "组别", "G4": "业务员",
        "E9": "=SUM(K13:K14)", "I9": 25.75, "L12": "隐藏的业务列",
        "A13": 10, "B13": "袖", "C13": "车缝", "D13": "装袖", "E13": "忽略",
        "F13": 0, "G13": 2.5, "H13": "忽略", "I13": "平车", "J13": "B",
        "K13": "=F13+G13", "L13": "15.25", "M13": "=K13*2", "N13": 25,
        "O13": "否", "P13": "设备类", "Q13": "a", "R13": "b", "S13": "c", "T13": "d",
        "A14": 11, "D14": " 备用工序1 ", "K14": "=F14+G14", "F15": 999,
        "D16": "备用工序1", "F16": "#REF!", "G16": "=SUM(F13:G13)",
        "A17": "X-01", "D17": "备用工序X", "D18": " 合 计：", "L18": 99,
        "A19": 99, "D19": "汇总后备注",
    }.items():
        sheet[coordinate] = value
    sheet.merge_cells("D12:H12")
    sheet.column_dimensions["L"].hidden = True


class ExcelParserTest(unittest.TestCase):
    def parse(self, content):
        with BytesIO(content) as source, checked_workbook(source) as book:
            return parse_workshop(source, book, "车间")

    def test_candidates_are_order_independent_and_d3_warnings_are_per_sheet(self):
        def populate(sheet):
            if sheet.title == "车间 (10)":
                sheet["D3"] = "  Ab-6 "
            elif sheet.title == "车间 (2)":
                sheet["D3"] = "different"
            else:
                sheet["D3"] = "#REF!"

        names = ("辅助", "车间 (2)", "车间初稿", "车间", "系统修改记录", "车间 (10)", "北区车间")
        results = [
            precheck_workbook(BytesIO(workbook_bytes(*order, populate=populate)), "SS27 ab-6")
            for order in (names, names[::-1])
        ]
        self.assertEqual(*results)
        result = results[0]
        self.assertTrue(result.has_candidates)
        self.assertEqual([entry.sheet_name for entry in result.candidates], ["车间 (10)", "车间 (2)", "车间", "北区车间"])
        self.assertEqual(result.recommended_sheet_name, "车间 (10)")
        self.assertIsNone(result.warning)
        self.assertIsNotNone(result.candidates[1].warning)
        self.assertEqual(result.candidates[0].customer_style_code, "Ab-6")
        self.assertIsNone(precheck_workbook(BytesIO(workbook_bytes("北区车间"))).recommended_sheet_name)
        self.assertEqual(precheck_workbook(BytesIO(workbook_bytes("车间"))).recommended_sheet_name, "车间")
        self.assertFalse(precheck_workbook(BytesIO(workbook_bytes("车间初稿", "分析表"))).has_candidates)

    def test_fixed_coordinates_gaps_spare_slots_and_footer(self):
        result = self.parse(workbook_bytes("车间", populate=put_operations))
        self.assertEqual(
            (result.customer_style_code, result.customer_name, result.style_desc, result.prod_group, result.merchandiser),
            ("ab-6", "客户", "款式", "组别", "业务员"),
        )
        self.assertIsNone(result.workshop_gtm)
        self.assertEqual(result.total_gtm, Decimal("25.75"))
        self.assertEqual([op.row_index for op in result.operations], [13, 14, 16, 17])
        self.assertEqual([op.is_spare for op in result.operations], [False, True, True, False])
        data = result.operations[0].values
        self.assertEqual(data, {
            "op_no": "10", "part_name": "袖", "work_type": "车缝", "op_name": "装袖",
            "val_f": Decimal(0), "val_g": Decimal("2.5"), "machine": "平车", "level": "B",
            "std_time": None, "sec_time": Decimal("15.25"), "score": None, "limit_qty": "25",
            "cancel_qty": "否", "machine_category": "设备类", "adj_1": "a", "adj_2": "b",
            "adj_3": "c", "adj_4": "d",
        })
        self.assertIsNone(result.operations[2].values["val_f"])
        self.assertIsNone(result.operations[2].values["val_g"])
        self.assertEqual(result.operations[2].formulas["val_g"], "=SUM(F13:G13)")

    def test_empty_sheet_and_trailing_non_operations(self):
        empty = self.parse(workbook_bytes("车间"))
        self.assertEqual(empty.operations, ())
        self.assertIsNone(empty.total_gtm)

        def populate(sheet):
            sheet["D13"] = "无编号工序"
            sheet["K16"] = "=SUM(K13:K15)"
            sheet["B17"] = "页脚备注"

        result = self.parse(workbook_bytes("车间", populate=populate))
        self.assertEqual([op.row_index for op in result.operations], [13])

    def test_stale_dimension_does_not_hide_metadata_or_operations(self):
        content = workbook_bytes("车间", populate=put_operations)
        stale = rewrite_workbook(content, SHEET, lambda data: data.replace(b'A3:T19', b'A1:A1'))
        self.assertNotEqual(content, stale)
        self.assertEqual(self.parse(content), self.parse(stale))
        self.assertEqual(precheck_workbook(BytesIO(stale)).candidates[0].customer_style_code, "ab-6")

    def test_shared_formula_indices_are_removed_and_true_edits_preserved(self):
        content = workbook_bytes("车间", populate=put_operations)
        first = self.parse(apply_shared_formula(content, 1))
        second = self.parse(apply_shared_formula(content, 99))
        edited = self.parse(apply_shared_formula(content, 99, formula="F13-G13"))
        self.assertEqual(first, second)
        self.assertEqual(first.workshop_gtm, Decimal("12.125"))
        self.assertEqual(first.operations[1].values["std_time"], Decimal("2.5"))
        self.assertEqual(first.operations[1].formulas["std_time"], "=F14+G14")
        self.assertEqual(edited.operations[1].formulas["std_time"], "=F14-G14")
        with self.assertRaises(WorkbookReadError):
            self.parse(apply_shared_formula(content, 7, has_anchor=False))

    def test_unreadable_is_distinct_from_zero_candidates(self):
        result = precheck_workbook(BytesIO(b"damaged"))
        self.assertIsNone(result.has_candidates)
        self.assertEqual(result.parse_status, "FAILED_MANUAL")
        self.assertEqual(result.candidates, [])

    def test_declared_dtd_and_archive_budget_are_rejected(self):
        content = workbook_bytes("车间")
        dtd = rewrite_workbook(content, SHEET, lambda data: b"<!DOCTYPE worksheet>" + data)
        self.assertEqual(precheck_workbook(BytesIO(dtd)).parse_status, "FAILED_MANUAL")
        with patch("app.modules.excel.parser.MAX_EXPANDED_BYTES", 1):
            self.assertEqual(precheck_workbook(BytesIO(content)).parse_status, "FAILED_MANUAL")
        with patch("app.modules.excel.parser.MAX_OPERATION_ROW", 13):
            with self.assertRaises(WorkbookReadError):
                self.parse(workbook_bytes("车间", populate=put_operations))
