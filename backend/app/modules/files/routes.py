import logging
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import func, or_, select
from starlette.background import BackgroundTask

from app.core.auth import AdminUser, CurrentUser, require_permissions
from app.core.config import file_storage_dir
from app.core.errors import ApiError
from app.db.models import File, FileVersion, Folder, User
from app.db.session import Database
from app.modules.excel.exporter import export_changelog
from app.modules.excel.precheck import ParseStatus
from app.modules.excel.tracking import VersionDiff, get_version_diff
from app.modules.files.blobs import CHUNK_SIZE, MAX_UPLOAD_BYTES, blob_path
from app.modules.files.service import (
    RETENTION, clear_checkout, commit_file, ensure_lock_owner, ensure_unlocked, file_audit,
    get_file, get_version, publish_version, purge_file,
)
from app.modules.folders.routes import _subtree_ids, get_folder


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])
recycle_router = APIRouter(prefix="/recycle-bin", tags=["recycle-bin"])
ViewFiles = Annotated[User, Depends(require_permissions("can_view_file"))]
UploadFiles = Annotated[User, Depends(require_permissions("can_upload_file"))]
UploadVersions = Annotated[User, Depends(require_permissions("can_upload_version"))]
ViewHistory = Annotated[User, Depends(require_permissions("can_view_history"))]
ViewDiff = Annotated[User, Depends(require_permissions("can_view_file", "can_view_history"))]
DownloadFiles = Annotated[User, Depends(require_permissions("can_download_file"))]
RestoreVersions = Annotated[User, Depends(require_permissions("can_restore_version"))]
RenameMove = Annotated[User, Depends(require_permissions("can_rename_move"))]
DeleteFiles = Annotated[User, Depends(require_permissions("can_delete_file"))]


class FileData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    folder_id: UUID
    filename: str
    extension: str
    current_version_id: UUID | None
    current_version_num: int
    lock_user_id: UUID | None
    locked_from_version_id: UUID | None
    locked_at: datetime | None
    is_deleted: bool
    deleted_at: datetime | None
    deleted_by: UUID | None
    purge_after: datetime | None
    created_by: UUID | None
    created_at: datetime


class VersionData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    file_id: UUID
    version_num: int
    based_on_version_id: UUID | None
    file_size: int
    sha256_hash: str
    change_summary: str
    selected_sheet_name: str | None
    uploaded_by: UUID
    created_at: datetime


class UploadResult(FileData):
    parse_status: ParseStatus | None = None
    parse_message: str | None = None


class VersionResult(VersionData):
    parse_status: ParseStatus | None = None
    parse_message: str | None = None


class RestoreOptions(BaseModel):
    selected_sheet_name: str | None = None
    confirm_plain_xlsx: StrictBool = False


class FilePatch(BaseModel):
    filename: str | None = Field(default=None, max_length=255)
    folder_id: UUID | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.filename is None and self.folder_id is None:
            raise ValueError("filename or folder_id is required")
        return self


class UnlockReason(BaseModel):
    reason: str = Field(min_length=1)


class VerifyDelete(BaseModel):
    confirm: StrictBool = False


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def checked_filename(value: str) -> tuple[str, str]:
    name = value.strip()
    if not name or len(name) > 255 or name in {".", ".."} or any(
        char in name for char in ("/", "\\", "\0", "\r", "\n")
    ):
        raise ApiError(400, "INVALID_FILENAME", "文件名无效")
    extension = Path(name).suffix.removeprefix(".").lower()
    if len(extension) > 32:
        raise ApiError(400, "INVALID_EXTENSION", "文件扩展名过长")
    return name, extension


def validate_upload(file: UploadFile) -> None:
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "单文件不能超过 50 MB")


def nonempty_text(value: str) -> str:
    value = value.strip()
    if not value or "\0" in value:
        raise ApiError(400, "INVALID_DESCRIPTION", "请填写有效的说明")
    return value


@router.get("")
def list_files(session: Database, user: ViewFiles, folder_id: UUID | None = None, q: str | None = None) -> list[FileData]:
    query = select(File).where(File.is_deleted.is_(False))
    if folder_id is not None:
        folder = get_folder(session, folder_id)
        if folder.folder_type in {"STYLE_ROOT", "GENERAL"}:
            query = query.where(File.folder_id.in_(_subtree_ids(session, folder.id)))
        else:
            query = query.where(File.folder_id == folder_id)
    if q and q.strip():
        term = q.strip()
        if "\0" in term:
            raise ApiError(400, "INVALID_SEARCH_QUERY", "搜索词含无效字符")
        query = query.join(Folder, Folder.id == File.folder_id).where(or_(
            File.filename.icontains(term, autoescape=True), Folder.style_code.icontains(term, autoescape=True),
        ))
    return [FileData.model_validate(file) for file in session.scalars(query.order_by(File.filename, File.id))]


@router.post("/upload", status_code=201)
def upload_file(
    session: Database, user: UploadFiles, request: Request,
    folder_id: Annotated[UUID, Form()], file: UploadFile, change_summary: Annotated[str, Form()] = "首次上传",
    selected_sheet_name: Annotated[str | None, Form()] = None,
    confirm_plain_xlsx: Annotated[bool, Form()] = False,
) -> UploadResult:
    validate_upload(file)
    folder = get_folder(session, folder_id)
    filename, extension = checked_filename(file.filename or "")
    record = File(
        id=uuid4(), folder_id=folder.id, filename=filename, extension=extension,
        department_id=folder.department_id, created_by=user.id, current_version_num=0,
    )
    session.add(record)
    result = publish_version(
        session, record, user, client_ip(request), source=file.file, change_summary=nonempty_text(change_summary),
        selected_sheet_name=selected_sheet_name, confirm_plain_xlsx=confirm_plain_xlsx,
    )
    return UploadResult.model_validate(record).model_copy(update={
        "parse_status": result.parse_status, "parse_message": result.parse_message,
    })


@router.post("/{file_id}/checkout")
def checkout(file_id: UUID, session: Database, user: UploadVersions, request: Request) -> FileData:
    file = get_file(session, file_id)
    ensure_unlocked(session, file)
    file.lock_user_id = user.id
    file.locked_from_version_id = file.current_version_id
    file.locked_at = session.scalar(select(func.clock_timestamp()))
    file_audit(session, file, "CHECKOUT", user, client_ip(request), version_id=str(file.current_version_id))
    commit_file(session)
    return FileData.model_validate(file)


@router.post("/{file_id}/cancel-checkout")
def cancel_checkout(file_id: UUID, session: Database, user: CurrentUser, request: Request) -> FileData:
    file = get_file(session, file_id)
    ensure_lock_owner(session, file, user)
    clear_checkout(file)
    file_audit(session, file, "CANCEL_CHECKOUT", user, client_ip(request))
    commit_file(session)
    return FileData.model_validate(file)


@router.post("/{file_id}/force-unlock")
def force_unlock(file_id: UUID, body: UnlockReason, session: Database, user: AdminUser, request: Request) -> FileData:
    file = get_file(session, file_id)
    if file.lock_user_id is None:
        raise ApiError(409, "CHECKOUT_REQUIRED", "文件当前未被检出")
    file_audit(session, file, "FORCE_UNLOCK", user, client_ip(request),
               reason=nonempty_text(body.reason), lock_user_id=str(file.lock_user_id))
    clear_checkout(file)
    commit_file(session)
    return FileData.model_validate(file)


@router.post("/{file_id}/versions", status_code=201)
def upload_version(
    file_id: UUID, session: Database, user: UploadVersions, request: Request,
    file: UploadFile, change_summary: Annotated[str, Form()],
    selected_sheet_name: Annotated[str | None, Form()] = None,
    confirm_plain_xlsx: Annotated[bool, Form()] = False,
) -> VersionResult:
    record = get_file(session, file_id)
    ensure_lock_owner(session, record, user)
    validate_upload(file)
    result = publish_version(
        session, record, user, client_ip(request), source=file.file, change_summary=nonempty_text(change_summary),
        selected_sheet_name=selected_sheet_name, confirm_plain_xlsx=confirm_plain_xlsx,
    )
    return VersionResult.model_validate(result.version).model_copy(update={
        "parse_status": result.parse_status, "parse_message": result.parse_message,
    })


@router.get("/{file_id}/versions")
def list_versions(file_id: UUID, session: Database, user: ViewHistory) -> list[VersionData]:
    get_file(session, file_id, read=True)
    versions = session.scalars(
        select(FileVersion).where(FileVersion.file_id == file_id).order_by(FileVersion.version_num.desc())
    )
    return [VersionData.model_validate(version) for version in versions]


@router.get("/{file_id}/versions/{version_id}/diff")
def version_diff(file_id: UUID, version_id: UUID, session: Database, user: ViewDiff) -> VersionDiff:
    get_file(session, file_id, read=True)
    get_version(session, file_id, version_id)
    return get_version_diff(session, version_id)


@router.get("/{file_id}/versions/{version_id}/export-with-changelog")
def export_version(
    file_id: UUID, version_id: UUID, session: Database, user: DownloadFiles, request: Request,
) -> Response:
    file = get_file(session, file_id, read=True)
    version = get_version(session, file_id, version_id)
    if file.extension != "xlsx":
        raise ApiError(400, "XLSX_REQUIRED", "仅支持导出 .xlsx 文件")
    diff = get_version_diff(session, version.id)
    author_ids = {version.uploaded_by} | {item.updated_by for item in diff.items if item.updated_by}
    names = dict(session.execute(select(User.id, User.real_name).where(User.id.in_(author_ids))).all())
    try:
        path = blob_path(file_storage_dir(), file_id, version.storage_path)
        with path.open("rb") as source:
            content = export_changelog(source, diff, version.version_num, names, version.uploaded_by)
    except Exception as exc:
        logger.warning("Could not generate XLSX changelog for version %s (%s)", version_id, type(exc).__name__)
        raise ApiError(500, "XLSX_EXPORT_FAILED", "无法生成含系统修改记录的副本，请核对原始文件") from exc

    file_audit(session, file, "DOWNLOAD", user, client_ip(request), version_id=str(version_id), with_changelog=True)
    session.commit()
    filename = f"{Path(file.filename).stem}_含系统修改记录.xlsx"
    return Response(
        content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{file_id}/versions/{version_id}/download")
def download_version(
    file_id: UUID, version_id: UUID, session: Database, user: DownloadFiles, request: Request,
) -> StreamingResponse:
    file = get_file(session, file_id, read=True)
    version = get_version(session, file_id, version_id)
    path = blob_path(file_storage_dir(), file_id, version.storage_path)
    try:
        # Open while holding the row's read lock so an in-flight download survives a concurrent purge.
        source = path.open("rb")
    except FileNotFoundError as exc:
        raise ApiError(404, "BLOB_NOT_FOUND", "文件内容不存在") from exc
    try:
        file_audit(session, file, "DOWNLOAD", user, client_ip(request), version_id=str(version_id))
        session.commit()
    except BaseException:
        source.close()
        raise

    def chunks():
        with source:
            while chunk := source.read(CHUNK_SIZE):
                yield chunk

    return StreamingResponse(
        chunks(), media_type="application/octet-stream", background=BackgroundTask(source.close),
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.filename, safe='')}",
            "Content-Length": str(version.file_size),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{file_id}/versions/{version_id}/restore", status_code=201)
def restore_version(
    file_id: UUID, version_id: UUID, session: Database, user: RestoreVersions, request: Request,
    options: RestoreOptions | None = None,
) -> VersionResult:
    file = get_file(session, file_id)
    ensure_unlocked(session, file)
    target = get_version(session, file_id, version_id)
    selection = options or RestoreOptions()
    result = publish_version(
        session, file, user, client_ip(request), restored=target, change_summary=f"由 V{target.version_num} 恢复",
        selected_sheet_name=selection.selected_sheet_name, confirm_plain_xlsx=selection.confirm_plain_xlsx,
    )
    return VersionResult.model_validate(result.version).model_copy(update={
        "parse_status": result.parse_status, "parse_message": result.parse_message,
    })


@router.patch("/{file_id}")
def patch_file(file_id: UUID, data: FilePatch, session: Database, user: RenameMove, request: Request) -> FileData:
    file = get_file(session, file_id)
    ensure_unlocked(session, file)
    old_name, old_folder = file.filename, file.folder_id
    if data.folder_id is not None:
        file.folder_id = get_folder(session, data.folder_id).id
    if data.filename is not None:
        file.filename, file.extension = checked_filename(data.filename)
    file_audit(session, file, "RENAME_MOVE", user, client_ip(request),
               old_filename=old_name, filename=file.filename,
               old_folder_id=str(old_folder), folder_id=str(file.folder_id))
    commit_file(session)
    return FileData.model_validate(file)


@router.delete("/{file_id}", status_code=204)
def soft_delete(file_id: UUID, session: Database, user: DeleteFiles, request: Request) -> Response:
    file = get_file(session, file_id)
    ensure_unlocked(session, file)
    now = session.scalar(select(func.clock_timestamp()))
    file.is_deleted = True
    file.deleted_at = now
    file.deleted_by = user.id
    file.purge_after = now + RETENTION
    file_audit(session, file, "SOFT_DELETE", user, client_ip(request))
    commit_file(session)
    return Response(status_code=204)


@recycle_router.get("")
def list_recycle_bin(session: Database, user: DeleteFiles) -> list[FileData]:
    files = session.scalars(
        select(File).where(File.is_deleted, File.purge_after >= func.statement_timestamp())
        .order_by(File.deleted_at.desc(), File.id)
    )
    return [FileData.model_validate(file) for file in files]


@recycle_router.post("/{file_id}/restore")
def restore_deleted(file_id: UUID, session: Database, user: DeleteFiles, request: Request) -> FileData:
    file = get_file(session, file_id, deleted=True)
    now = session.scalar(select(func.clock_timestamp()))
    if file.purge_after is None or now > file.purge_after:
        raise ApiError(410, "RECYCLE_ENTRY_EXPIRED", "文件已超过 30 天恢复期限")
    file.is_deleted = False
    file.deleted_at = None
    file.deleted_by = None
    file.purge_after = None
    file_audit(session, file, "RESTORE_FILE", user, client_ip(request))
    commit_file(session)
    return FileData.model_validate(file)


@recycle_router.delete("/{file_id}/permanent", status_code=204)
def permanent_delete(
    file_id: UUID, session: Database, user: AdminUser, request: Request, data: VerifyDelete | None = None,
) -> Response:
    if data is None or data.confirm is not True:
        raise ApiError(400, "CONFIRM_REQUIRED", "请二次确认永久删除")
    purge_file(session, get_file(session, file_id, deleted=True), user, client_ip(request))
    return Response(status_code=204)
