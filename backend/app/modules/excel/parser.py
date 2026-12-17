import re
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import chain, islice, repeat
from typing import BinaryIO
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from openpyxl import load_workbook
from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.formula.translate import TranslatorError
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.workbook.workbook import Workbook


MANUAL_MESSAGE = "工作簿无法安全解析，请人工核对原始文件"
MAX_ARCHIVE_MEMBERS = 4_096
MAX_EXPANDED_BYTES = 128 * 1024**2
MAX_XML_PROLOG_BYTES = 64 * 1024
MAX_OPERATION_ROW = 100_000
FIRST_OPERATION_ROW = 13

SPARE_NAME = re.compile(r"备用工序\d+")
SUMMARY_LABEL = re.compile(r"(?:工序|车间|工时|标准工时|GTM|积分)?(?:合计|总计|小计|汇总)(?:GTM|工时)?[:：]?", re.I)

# Map zero-based Excel columns to the contract's field names.
OPERATION_FIELDS = {
    0: "op_no", 1: "part_name", 2: "work_type", 3: "op_name",
    5: "val_f", 6: "val_g", 8: "machine", 9: "level", 10: "std_time",
    11: "sec_time", 12: "score", 13: "limit_qty", 14: "cancel_qty",
    15: "machine_category", 16: "adj_1", 17: "adj_2", 18: "adj_3", 19: "adj_4",
}
NUMERIC_COLUMNS = {5, 6, 10, 11, 12}


class WorkbookReadError(ValueError):
    """The workbook cannot be read safely."""


@dataclass(frozen=True)
class Operation:
    row_index: int
    values: dict[str, str | Decimal | None]
    formulas: dict[str, str]
    is_spare: bool


@dataclass(frozen=True)
class Workshop:
    sheet_name: str
    customer_style_code: str | None
    customer_name: str | None
    style_desc: str | None
    prod_group: str | None
    merchandiser: str | None
    workshop_gtm: Decimal | None
    total_gtm: Decimal | None
    operations: tuple[Operation, ...]


class _RootReached(Exception):
    pass


def _reject_doctype(*_args) -> None:
    raise WorkbookReadError("DTD is not supported in XLSX parts")


def _root_reached(*_args) -> None:
    raise _RootReached


def check_package(source: BinaryIO) -> None:
    source.seek(0)
    with ZipFile(source) as archive:
        members = archive.infolist()
        if (
            len(members) > MAX_ARCHIVE_MEMBERS
            or sum(member.file_size for member in members) > MAX_EXPANDED_BYTES
            or len({member.filename for member in members}) != len(members)
            or any(member.flag_bits & 1 for member in members)
        ):
            raise WorkbookReadError("Unsupported XLSX archive layout")

        # Check the XML prolog before openpyxl reads any package parts, including
        # parts referenced by relationships. A DTD can only occur before the root.
        for member in members:
            if member.is_dir():
                continue
            parser = expat.ParserCreate()
            parser.StartDoctypeDeclHandler = _reject_doctype

            parser.StartElementHandler = _root_reached
            with archive.open(member) as part:
                try:
                    remaining = MAX_XML_PROLOG_BYTES
                    while remaining:
                        chunk = part.read(min(4096, remaining))
                        parser.Parse(chunk, not chunk)
                        if not chunk:
                            break
                        remaining -= len(chunk)
                    else:
                        raise WorkbookReadError("XLSX part prolog exceeds the parsing budget")
                except (_RootReached, expat.ExpatError):
                    # Binary parts also live in the ZIP. openpyxl validates the
                    # syntax of whichever XML parts it actually uses.
                    continue


@contextmanager
def workbook_errors() -> Iterator[None]:
    try:
        yield
    except (
        BadZipFile, InvalidFileException, SyntaxError, ZlibError, EOFError, OSError, TranslatorError,
        AttributeError, LookupError, TypeError, ValueError, OverflowError, RuntimeError,
    ) as exc:
        raise WorkbookReadError(MANUAL_MESSAGE) from exc


@contextmanager
def open_workbook(source: BinaryIO, *, data_only: bool = True) -> Iterator[Workbook]:
    with workbook_errors():
        book = load_workbook(source, read_only=True, data_only=data_only, keep_links=False)
    try:
        yield book
    finally:
        book.close()


@contextmanager
def checked_workbook(source: BinaryIO) -> Iterator[Workbook]:
    with workbook_errors():
        check_package(source)
    with open_workbook(source) as book:
        yield book


def cell_text(cell: ReadOnlyCell | None) -> str | None:
    if cell is None or cell.value is None or cell.data_type == "e" or isinstance(cell.value, bool):
        return None
    if isinstance(cell.value, float) and cell.value.is_integer():
        return str(int(cell.value))
    return str(cell.value).strip() or None


def _cell_number(cell: ReadOnlyCell | None) -> Decimal | None:
    value = cell_text(cell)
    if value is None:
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _parse_rows(values, formulas) -> tuple[Operation, ...]:
    operations = []
    last_effective = 0
    after_blank = False
    for row_index, (row, formula_row) in enumerate(zip(values, formulas, strict=True), FIRST_OPERATION_ROW):
        if row_index > MAX_OPERATION_ROW:
            raise WorkbookReadError("Worksheet exceeds the row parsing budget")

        identity = [cell_text(cell) for cell in row[:4]]
        if any(label and SUMMARY_LABEL.fullmatch("".join(label.split())) for label in identity):
            break
        has_identity_formula = any(cell.data_type == "f" for cell in formula_row[:4])
        if not any(identity) and not has_identity_formula:
            after_blank = True
            continue

        row_values = {
            field: _cell_number(row[column]) if column in NUMERIC_COLUMNS else cell_text(row[column])
            for column, field in OPERATION_FIELDS.items()
        }
        row_formulas = {}
        for column, field in OPERATION_FIELDS.items():
            cell = formula_row[column]
            if cell.data_type == "f":
                # openpyxl expands shared formulas to ordinary per-cell A1
                # text, independently of the shared formula group's index.
                if not isinstance(cell.value, str) or not cell.value.startswith("=") or len(cell.value) == 1:
                    raise WorkbookReadError("Unsupported or incomplete worksheet formula")
                row_formulas[field] = cell.value

        op_name = identity[3]
        operations.append(Operation(row_index, row_values, row_formulas, bool(op_name and SPARE_NAME.fullmatch(op_name))))
        if not after_blank or identity[0] or op_name or any(formula_row[i].data_type == "f" for i in (0, 3)):
            last_effective = len(operations)
            after_blank = False
    return tuple(operations[:last_effective])


def parse_workshop(source: BinaryIO, values_book: Workbook, sheet_name: str) -> Workshop:
    """Parse the chosen sheet of a workbook opened by checked_workbook."""
    with workbook_errors(), open_workbook(source, data_only=False) as formulas_book:
        values = values_book[sheet_name]
        formulas = formulas_book[sheet_name]
        # Some producers leave stale dimension metadata. Only real rows and
        # fixed business columns determine the result.
        values.reset_dimensions()
        formulas.reset_dimensions()
        with closing(values.iter_rows(min_row=3, max_row=9, max_col=9)) as metadata:
            row3, row4, *_, row9 = islice(chain(metadata, repeat((None,) * 9)), 7)
        with (
            closing(values.iter_rows(min_row=FIRST_OPERATION_ROW, max_col=20)) as value_rows,
            closing(formulas.iter_rows(min_row=FIRST_OPERATION_ROW, max_col=20)) as formula_rows,
        ):
            operations = _parse_rows(value_rows, formula_rows)
        return Workshop(
            sheet_name=sheet_name,
            customer_style_code=cell_text(row3[3]),
            customer_name=cell_text(row3[5]),
            style_desc=cell_text(row3[8]),
            prod_group=cell_text(row4[0]),
            merchandiser=cell_text(row4[6]),
            workshop_gtm=_cell_number(row9[4]),
            total_gtm=_cell_number(row9[8]),
            operations=operations,
        )
