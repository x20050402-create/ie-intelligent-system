import re
from contextlib import closing
from dataclasses import dataclass
from typing import BinaryIO, Literal

from openpyxl.workbook.workbook import Workbook

from app.modules.excel.parser import (
    MANUAL_MESSAGE, WorkbookReadError, cell_text, checked_workbook, workbook_errors,
)


NUMBERED_SHEET = re.compile(r"车间 \(([0-9]+)\)")
EXCLUDED_SHEETS = {"车间初稿", "系统修改记录"}
ParseStatus = Literal["SUCCESS", "FAILED_MANUAL"]


@dataclass(frozen=True)
class SheetCandidate:
    sheet_name: str
    customer_style_code: str | None = None
    warning: str | None = None
    parse_status: ParseStatus = "SUCCESS"


@dataclass(frozen=True)
class PrecheckResult:
    has_candidates: bool | None
    candidates: list[SheetCandidate]
    recommended_sheet_name: str | None = None
    expected_style_code: str | None = None
    warning: str | None = None
    parse_status: ParseStatus = "SUCCESS"
    parse_message: str | None = None


def _candidate_order(name: str) -> tuple[int, int, str]:
    match = NUMBERED_SHEET.fullmatch(name)
    if match:
        return 0, -int(match[1]), name
    return (1 if name == "车间" else 2), 0, name


def candidate_sheet_names(book: Workbook) -> list[str]:
    names = [sheet.title for sheet in book.worksheets if "车间" in sheet.title and sheet.title not in EXCLUDED_SHEETS]
    if any(len(name) > 128 for name in names):
        raise WorkbookReadError(MANUAL_MESSAGE)
    return sorted(names, key=_candidate_order)


def _style_matches(style_folder_code: str, customer_style_code: str) -> bool:
    folder_norm = re.sub(r"\s+", " ", style_folder_code.strip()).casefold()
    d3_norm = re.sub(r"\s+", " ", customer_style_code.strip()).casefold()
    if d3_norm == folder_norm:
        return True
    tokens = folder_norm.split(" ")
    if len(tokens) > 1 and (d3_norm == tokens[-1] or d3_norm == " ".join(tokens[1:])):
        return True
    return False


def scan_candidate(book: Workbook, name: str, style_folder_code: str | None) -> SheetCandidate:
    try:
        with workbook_errors():
            sheet = book[name]
            sheet.reset_dimensions()
            with closing(sheet.iter_rows(min_row=3, max_row=3, min_col=4, max_col=4)) as rows:
                (cell,) = next(rows, (None,))
            customer_style_code = cell_text(cell)
    except WorkbookReadError:
        return SheetCandidate(sheet_name=name, warning=MANUAL_MESSAGE, parse_status="FAILED_MANUAL")

    warning = None
    if style_folder_code and customer_style_code and not _style_matches(style_folder_code, customer_style_code):
        warning = "D3 客户款号与所属款号目录不一致，请核对"
    return SheetCandidate(name, customer_style_code, warning)


def precheck_workbook(source: BinaryIO, style_folder_code: str | None = None) -> PrecheckResult:
    expected = re.sub(r"\s+", " ", style_folder_code.strip()) if style_folder_code and style_folder_code.strip() else None
    try:
        with checked_workbook(source) as book:
            names = candidate_sheet_names(book)
            candidates = [scan_candidate(book, name, style_folder_code) for name in names]
    except WorkbookReadError:
        return PrecheckResult(
            None, [], expected_style_code=expected, parse_status="FAILED_MANUAL", parse_message=MANUAL_MESSAGE,
        )

    recommended = candidates[0] if candidates and _candidate_order(candidates[0].sheet_name)[0] < 2 else None
    return PrecheckResult(
        has_candidates=bool(candidates),
        candidates=candidates,
        recommended_sheet_name=recommended.sheet_name if recommended else None,
        expected_style_code=expected,
        warning=recommended.warning if recommended else None,
        parse_status=recommended.parse_status if recommended else "SUCCESS",
        parse_message=MANUAL_MESSAGE if recommended and recommended.parse_status == "FAILED_MANUAL" else None,
    )
