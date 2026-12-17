import unittest
from dataclasses import replace
from decimal import Decimal
from io import BytesIO

from app.modules.excel.parser import WorkbookReadError, checked_workbook, parse_workshop
from app.modules.sql_qa.sync import validate_workshop_for_sync
from test_excel_parser import put_operations, workbook_bytes


class WorkshopSyncValidationTest(unittest.TestCase):
    def test_parsed_rows_and_sql_storage_bounds(self):
        with BytesIO(workbook_bytes("车间", populate=put_operations)) as source, checked_workbook(source) as book:
            workshop = parse_workshop(source, book, "车间")
        validate_workshop_for_sync(workshop)

        with self.assertRaises(WorkbookReadError):
            validate_workshop_for_sync(replace(workshop, customer_name="甲" * 129))

        operation = workshop.operations[0]
        for field, value in (("op_no", "x" * 33), ("sec_time", Decimal("99999999.99995")), ("op_name", "甲\x00乙")):
            with self.subTest(field=field), self.assertRaises(WorkbookReadError):
                row = replace(operation, values={**operation.values, field: value})
                validate_workshop_for_sync(replace(workshop, operations=(row,)))
        spare = replace(operation, is_spare=True, values={**operation.values, "sec_time": Decimal("100000000")})
        validate_workshop_for_sync(replace(workshop, operations=(spare,)))
