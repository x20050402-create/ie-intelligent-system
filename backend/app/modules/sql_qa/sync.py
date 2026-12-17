from decimal import Decimal
from uuid import UUID

from sqlalchemy import String, delete, func, insert, select
from sqlalchemy.orm import Session

from app.db.models import File, FileVersion, Folder, StyleOperation, StyleSheet
from app.modules.excel.parser import WorkbookReadError, Workshop


SHEET_FIELDS = (
    "sheet_name", "customer_style_code", "customer_name", "style_desc",
    "prod_group", "merchandiser", "workshop_gtm", "total_gtm",
)
NUMERIC_OVERFLOW = Decimal("99999999.99995")


def _fits(value: str | Decimal | None, column_type) -> bool:
    if isinstance(value, str):
        return "\x00" not in value and (
            not isinstance(column_type, String) or column_type.length is None or len(value) <= column_type.length
        )
    if isinstance(value, Decimal):
        return value.is_finite() and abs(value) < NUMERIC_OVERFLOW
    return True


def validate_workshop_for_sync(workshop: Workshop) -> None:
    """Reject unrepresentable data before the Diff batch is built."""
    for field in SHEET_FIELDS:
        if not _fits(getattr(workshop, field), StyleSheet.__table__.c[field].type):
            raise WorkbookReadError("Workshop metadata exceeds SQL column bounds")
    for operation in workshop.operations:
        if not operation.is_spare and any(
            not _fits(value, StyleOperation.__table__.c[field].type)
            for field, value in operation.values.items()
        ):
            raise WorkbookReadError("Workshop operation exceeds SQL column bounds")


def clear_workshop(session: Session, file_id: UUID) -> None:
    # ON DELETE CASCADE also clears the corresponding operations.
    session.execute(delete(StyleSheet).where(StyleSheet.file_id == file_id))


def sync_workshop(session: Session, file: File, version: FileVersion, workshop: Workshop) -> None:
    """Replace the effective worksheet and its rows inside the locked publish transaction."""
    folder_code = session.scalar(select(Folder.style_code).where(Folder.id == file.folder_id))
    sheet = session.scalar(select(StyleSheet).where(StyleSheet.file_id == file.id))
    if sheet is None:
        sheet = StyleSheet(file_id=file.id)
        session.add(sheet)
    else:
        session.execute(delete(StyleOperation).where(StyleOperation.style_sheet_id == sheet.id))

    sheet.version_id = version.id
    sheet.version_num = version.version_num
    sheet.style_folder_code = folder_code or ""
    sheet.department_id = file.department_id
    sheet.updated_at = func.now()
    for field in SHEET_FIELDS:
        setattr(sheet, field, getattr(workshop, field))
    session.flush()
    rows = [
        {"style_sheet_id": sheet.id, "row_index": operation.row_index, **operation.values}
        for operation in workshop.operations
        if not operation.is_spare
    ]
    if rows:
        session.execute(insert(StyleOperation.__table__), rows)
