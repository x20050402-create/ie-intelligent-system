from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, UploadFile
from sqlalchemy import select

from app.core.auth import require_permissions
from app.core.errors import ApiError
from app.db.models import ExcelDiffBatch, ExcelDiffItem, User
from app.db.session import Database
from app.modules.excel.precheck import PrecheckResult, precheck_workbook
from app.modules.excel.tracking import DiffItemData, DiffItemPatch, update_diff_item
from app.modules.files.routes import UploadVersions, validate_upload
from app.modules.files.service import get_file
from app.modules.folders.routes import get_folder


router = APIRouter(prefix="/excel", tags=["excel"])
PrecheckUser = Annotated[User, Depends(require_permissions("can_upload_file", "can_upload_version", any_of=True))]


@router.post("/precheck")
def precheck(
    session: Database, user: PrecheckUser, file: UploadFile,
    folder_id: Annotated[UUID | None, Form()] = None,
) -> PrecheckResult:
    validate_upload(file)
    if Path((file.filename or "").strip()).suffix.lower() != ".xlsx":
        raise ApiError(400, "XLSX_REQUIRED", "请上传 .xlsx 文件")
    folder = get_folder(session, folder_id) if folder_id else None
    return precheck_workbook(file.file, folder.style_code if folder else None)


@router.patch("/diff-items/{item_id}")
def patch_diff_item(
    item_id: UUID, body: DiffItemPatch, session: Database, user: UploadVersions,
) -> list[DiffItemData]:
    if body.action is None and "reason" not in body.model_fields_set:
        raise ApiError(400, "DIFF_UPDATE_REQUIRED", "请提供修改原因或确认操作")
    reference = session.execute(
        select(ExcelDiffBatch.file_id, ExcelDiffBatch.id)
        .join(ExcelDiffItem, ExcelDiffItem.batch_id == ExcelDiffBatch.id)
        .where(ExcelDiffItem.id == item_id)
    ).one_or_none()
    if reference is None or reference.file_id is None:
        raise ApiError(404, "DIFF_ITEM_NOT_FOUND", "修改记录不存在")
    get_file(session, reference.file_id, read=True)
    return update_diff_item(session, reference.id, item_id, body, user.id)
