import unittest
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree as ET

from app.modules.excel.diff import compare_operations
from app.modules.excel.parser import Operation, checked_workbook, parse_workshop
from test_excel_parser import SHEET, XML, rewrite_workbook, workbook_bytes


def operation(row, number, name, *, part="袖", work="车缝", **fields):
    spare = name.startswith("备用工序")
    return Operation(row, {"op_no": number, "op_name": name, "part_name": part, "work_type": work, **fields}, {}, spare)


def parse(content):
    with BytesIO(content) as source, checked_workbook(source) as book:
        return parse_workshop(source, book, "车间")


def shared_workbook(index, *, shift=0, change=False):
    def fill(sheet):
        sheet["E9"], sheet["I9"] = 12.5, 33
        for offset in range(2):
            row = 13 + shift + offset
            sheet[f"A{row}"], sheet[f"D{row}"] = offset + 1, "装袖"
            sheet[f"F{row}"], sheet[f"G{row}"] = 1.5, 2
            sheet[f"L{row}"] = f"=F{row}{'-' if change else '+'}G{row}"
            sheet[f"K{row}"], sheet[f"M{row}"] = f"=F{row}*{index}", f"=K{row}*{index}"

    def shared(data):
        root = ET.fromstring(data)
        for offset in range(2):
            row = 13 + shift + offset
            cell = root.find(f".//{XML}c[@r='L{row}']")
            formula = cell.find(f"{XML}f")
            formula.set("t", "shared")
            formula.set("si", str(index))
            if offset == 0:
                formula.set("ref", f"L{row}:L{row + 1}")
            else:
                formula.text = None
            cell.find(f"{XML}v").text = str(index + 1)
        return ET.tostring(root)

    return rewrite_workbook(workbook_bytes("车间", populate=fill), SHEET, shared)


class ExcelDiffTest(unittest.TestCase):
    def test_slots_first_and_only_business_columns(self):
        old = (
            operation(13, "1", "备用工序1"), operation(14, "2", "翻领"),
            operation(15, "3", "装袋", val_f=Decimal("3.00"), std_time=Decimal("1"), score=Decimal("4")),
            operation(16, "4", "备用工序1"),
        )
        new = (
            operation(13, "3", "装袋", val_f=Decimal("3"), std_time=Decimal("9"), score=Decimal("6")),
            operation(14, "1", "翻领"), operation(15, "2", "备用工序8"), operation(16, "4", "备用工序2"),
        )
        self.assertEqual(
            [(i.row_index, i.op_no, i.change_type) for i in compare_operations(old, new)],
            [(14, "1", "ADD"), (14, "2", "DELETE")],
        )

    def test_duplicate_and_blank_numbers_only_match_at_same_remaining_position(self):
        old = (
            operation(13, "1", "装袖"), operation(14, "1", "压袖"),
            operation(15, None, "车袖"), operation(16, None, "锁眼"),
            operation(18, None, "钉扣"), operation(19, "5", "装袋"),
        )
        new = (
            operation(13, None, "拆袖"), operation(14, "5", "装袋"),
            operation(15, "2", "车袖"), operation(16, "8", "备用工序1"),
            operation(17, None, "压袖"), operation(20, "7", "钉扣"),
        )
        changes = compare_operations(old, new)
        self.assertEqual([(i.row_index, i.field_name, i.change_type) for i in changes], [
            (13, "op_name", "MODIFY"),
            (14, "operation", "MANUAL_CHECK"),
            (16, "operation", "MANUAL_CHECK"), (17, "operation", "MANUAL_CHECK"),
            (18, "operation", "MANUAL_CHECK"), (20, "operation", "ADD"),
        ])
        self.assertTrue(all(not i.is_confirmed for i in changes if i.change_type == "MANUAL_CHECK"))

    def test_similarity_tie_breaking_and_one_to_one(self):
        old = (
            operation(13, "1", "ATTACH  SLEEVE", part="  Left  Arm ", work="SEW"),
            operation(15, "2", "attach sleeve", part="LEFT ARM", work=" sew "),
            operation(20, "3", "ZZZZ", part="left arm", work="sew"),
            operation(22, "4", "attach sleeve", part="right arm", work="sew"),
            operation(30, "5", "attach sleeve", part="left arm", work="sew"),
            operation(32, "6", "wxyz", part="left arm", work="sew"),
        )
        new = (
            operation(14, "8", "attach sleeve", part="left arm", work="sew"),
            operation(16, "9", "attach sleev", part="left arm", work="sew"),
            operation(21, "10", "different", part="left arm", work="sew"),
            operation(23, "11", "attach sleeve", part="left arm", work="finish"),
            operation(29, "12", "attach sleeve", part="left arm", work="sew"),
            operation(31, "13", "attach sleeve", part="left arm", work="sew"),
            operation(33, "14", "wxya", part="left arm", work="sew"),
        )
        changes = compare_operations(old, new)
        self.assertEqual(changes, compare_operations(old[::-1], new[::-1]))
        suspects = [change for change in changes if change.change_type == "SUSPECT_OP_NO_CHANGE"]
        self.assertEqual([(i.old_value, i.new_value) for i in suspects], [
            ("1", "8"), ("5", "12"), ("2", "13"), ("6", "14"),
        ])
        self.assertTrue(all(not i.is_confirmed for i in suspects))
        self.assertEqual({i.op_no for i in changes if i.change_type == "DELETE"}, {"3", "4"})
        self.assertEqual({i.op_no for i in changes if i.change_type == "ADD"}, {"9", "10", "11"})

    def test_shared_formula_index_cache_and_reference_shift_are_ignored(self):
        old = parse(shared_workbook(1))
        self.assertEqual((old.workshop_gtm, old.total_gtm), (Decimal("12.5"), Decimal("33")))
        self.assertEqual(compare_operations(old.operations, parse(shared_workbook(8)).operations), [])
        self.assertEqual(compare_operations(old.operations, parse(shared_workbook(8, shift=2)).operations), [])
        changes = compare_operations(old.operations, parse(shared_workbook(8, shift=2, change=True)).operations)
        self.assertEqual([(i.field_name, i.old_value, i.new_value) for i in changes], [
            ("sec_time", "=F13+G13", "=F15-G15"), ("sec_time", "=F14+G14", "=F16-G16"),
        ])

    def test_equal_formula_cache_is_ignored_but_formula_to_literal_is_recorded(self):
        def fill(sheet):
            sheet["A13"], sheet["D13"], sheet["L13"] = 1, "装袖", 2

        old = parse(shared_workbook(1))
        new = parse(workbook_bytes("车间", populate=fill))
        changes = compare_operations(old.operations, new.operations)
        self.assertEqual([(i.old_value, i.new_value) for i in changes if i.field_name == "sec_time"], [
            ("=F13+G13", "2"),
        ])
