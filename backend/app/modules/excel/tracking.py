from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import file_storage_dir
from app.core.errors import ApiError
from app.db.models import ExcelDiffBatch, ExcelDiffItem, FileVersion
from app.modules.excel.diff import compare_operations, operation_number, row_change
from app.modules.excel.parser import MANUAL_MESSAGE, WorkbookReadError, Workshop, checked_workbook, parse_workshop
from app.modules.excel.precheck import ParseStatus
from app.modules.files.blobs import blob_path


class DiffItemData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    batch_id: UUID
    row_index: int
    op_no: str | None
    part_name: str | None
    work_type: str | None
    op_name: str | None
    field_name: str
    change_type: str
    old_value: str | None
    new_value: str | None
    reason: str | None
    is_confirmed: bool
    updated_by: UUID | None
    updated_at: datetime | None


class DiffBatchData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    file_id: UUID
    from_version_id: UUID | None
    to_version_id: UUID
    sheet_name: str
    workshop_gtm_before: Decimal | None
    workshop_gtm_after: Decimal | None
    total_gtm_before: Decimal | None
    total_gtm_after: Decimal | None
    needs_manual_confirm_count: int
    parse_status: ParseStatus
    parse_message: str | None
    created_at: datetime


class VersionDiff(BaseModel):
    batch: DiffBatchData | None
    items: list[DiffItemData]


class DiffItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = None
    action: Literal["CONFIRM", "REJECT"] | None = None


def read_workshop(root: Path, version: FileVersion) -> Workshop:
    try:
        path = blob_path(root, version.file_id, version.storage_path)
        with path.open("rb") as source, checked_workbook(source) as book:
            return parse_workshop(source, book, version.selected_sheet_name)
    except OSError as exc:
        raise WorkbookReadError(MANUAL_MESSAGE) from exc


def _previous_workshop(
    session: Session, root: Path, version: FileVersion, previous_id: UUID | None,
) -> tuple[UUID | None, Workshop | None]:
    if previous_id is None:
        return None, None
    previous = session.get(FileVersion, previous_id)
    # Known failed uploads are not baselines. Stop at a successful plain or
    # legacy publish, whose formal sheet was never selected.
    versions = session.execute(
        select(FileVersion, ExcelDiffBatch.parse_status)
        .outerjoin(ExcelDiffBatch, ExcelDiffBatch.to_version_id == FileVersion.id)
        .where(FileVersion.file_id == version.file_id, FileVersion.version_num <= previous.version_num)
        .order_by(FileVersion.version_num.desc())
    )
    for candidate, status in versions:
        if status != "FAILED_MANUAL":
            workshop = read_workshop(root, candidate) if candidate.selected_sheet_name else None
            return (candidate.id if workshop is not None else None), workshop
    return None, None


def record_version_diff(
    session: Session, root: Path, version: FileVersion, previous_id: UUID | None,
    workshop: Workshop | None, status: ParseStatus,
) -> ParseStatus:
    batch = ExcelDiffBatch(
        file_id=version.file_id, from_version_id=previous_id, to_version_id=version.id,
        sheet_name=version.selected_sheet_name or "", parse_status=status,
    )
    changes = []
    if workshop is not None:
        try:
            baseline_id, baseline = _previous_workshop(session, root, version, previous_id)
            summaries = (
                baseline.workshop_gtm if baseline else None, workshop.workshop_gtm,
                baseline.total_gtm if baseline else None, workshop.total_gtm,
            )
            if any(value is not None and abs(value) >= Decimal("99999999.99995") for value in summaries):
                raise WorkbookReadError(MANUAL_MESSAGE)
            if baseline is not None:
                changes = compare_operations(baseline.operations, workshop.operations)
                for item in changes:
                    if any(value is not None and len(value) > limit for value, limit in (
                        (item.op_no, 32), (item.part_name, 128), (item.work_type, 64),
                    )):
                        raise WorkbookReadError(MANUAL_MESSAGE)
            batch.from_version_id = baseline_id
            (batch.workshop_gtm_before, batch.workshop_gtm_after,
             batch.total_gtm_before, batch.total_gtm_after) = summaries
        except WorkbookReadError:
            batch.parse_status = "FAILED_MANUAL"
            changes = []
    if batch.parse_status == "FAILED_MANUAL":
        batch.parse_message = MANUAL_MESSAGE
    batch.needs_manual_confirm_count = sum(not item.is_confirmed for item in changes)
    session.add(batch)
    if changes:
        session.flush()
        session.add_all(ExcelDiffItem(batch_id=batch.id, **asdict(item)) for item in changes)
    return batch.parse_status


def get_version_diff(session: Session, version_id: UUID) -> VersionDiff:
    batch = session.scalar(
        select(ExcelDiffBatch).where(ExcelDiffBatch.to_version_id == version_id).with_for_update(read=True)
    )
    if batch is None:
        return VersionDiff(batch=None, items=[])
    items = session.scalars(select(ExcelDiffItem).where(ExcelDiffItem.batch_id == batch.id).order_by(
        ExcelDiffItem.row_index, ExcelDiffItem.change_type, ExcelDiffItem.field_name,
        ExcelDiffItem.old_value, ExcelDiffItem.new_value, ExcelDiffItem.id,
    ))
    return VersionDiff(
        batch=DiffBatchData.model_validate(batch),
        items=[DiffItemData.model_validate(item) for item in items],
    )


def _split_suspect(
    session: Session, batch: ExcelDiffBatch, item: ExcelDiffItem,
) -> list[ExcelDiffItem]:
    root = file_storage_dir()
    before = session.get(FileVersion, batch.from_version_id)
    after = session.get(FileVersion, batch.to_version_id)
    try:
        old = next(row for row in read_workshop(root, before).operations
                   if operation_number(row) == item.old_value and not row.is_spare)
        new = next(row for row in read_workshop(root, after).operations
                   if row.row_index == item.row_index and operation_number(row) == item.new_value and not row.is_spare)
    except (StopIteration, WorkbookReadError) as exc:
        raise ApiError(500, "DIFF_SOURCE_UNAVAILABLE", "无法读取疑似变更的原始工序") from exc
    # Field changes for this pair cease to exist once the rows are unrelated.
    session.execute(delete(ExcelDiffItem).where(
        ExcelDiffItem.batch_id == batch.id, ExcelDiffItem.row_index == item.row_index,
        ExcelDiffItem.change_type == "MODIFY",
    ))
    session.delete(item)
    return [
        ExcelDiffItem(batch_id=batch.id, reason=item.reason, **asdict(row_change(row, kind, added=added)))
        for row, kind, added in ((old, "DELETE", False), (new, "ADD", True))
    ]


def update_diff_item(
    session: Session, batch_id: UUID, item_id: UUID, patch: DiffItemPatch, actor_id: UUID,
) -> list[DiffItemData]:
    batch = session.get(ExcelDiffBatch, batch_id, with_for_update=True)
    item = session.get(ExcelDiffItem, item_id, populate_existing=True)
    if batch is None or item is None or item.batch_id != batch_id:
        raise ApiError(404, "DIFF_ITEM_NOT_FOUND", "修改记录不存在")
    if patch.action and (item.change_type != "SUSPECT_OP_NO_CHANGE" or item.is_confirmed):
        raise ApiError(409, "DIFF_ITEM_NOT_PENDING", "该修改记录没有待确认的疑似改号")
    if "reason" in patch.model_fields_set:
        item.reason = patch.reason
    if patch.action == "CONFIRM":
        item.is_confirmed = True
    items = _split_suspect(session, batch, item) if patch.action == "REJECT" else [item]
    now = datetime.now(timezone.utc)
    for updated in items:
        updated.updated_by = actor_id
        updated.updated_at = now
    session.add_all(items)
    session.flush()
    if patch.action:
        batch.needs_manual_confirm_count = session.scalar(select(func.count()).select_from(ExcelDiffItem).where(
            ExcelDiffItem.batch_id == batch.id, ExcelDiffItem.is_confirmed.is_(False),
        ))
    result = [DiffItemData.model_validate(updated) for updated in items]
    session.commit()
    return result
