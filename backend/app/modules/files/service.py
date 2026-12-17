import logging
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.config import file_storage_dir, rag_auto_index
from app.core.errors import ApiError
from app.db.models import File, FileVersion, User
from app.modules.excel.parser import MANUAL_MESSAGE, WorkbookReadError, Workshop, checked_workbook, parse_workshop
from app.modules.excel.precheck import ParseStatus, candidate_sheet_names
from app.modules.excel.tracking import record_version_diff
from app.modules.files.blobs import UploadTooLarge, blob_path, store_blob, sync_directory
from app.modules.files.storage import backup_protection, lock_storage
from app.modules.sql_qa.sync import clear_workshop, sync_workshop, validate_workshop_for_sync


logger = logging.getLogger(__name__)
RETENTION = timedelta(days=30)


class FileLocked(ApiError):
    def __init__(self, session: Session, file: File):
        super().__init__(423, "FILE_LOCKED", "文件已被检出锁定")
        self.lock_info = {
            "lock_user_name": session.scalar(select(User.real_name).where(User.id == file.lock_user_id)),
            "locked_at": file.locked_at,
        }


def get_file(session: Session, file_id: UUID, *, deleted: bool = False, read: bool = False) -> File:
    file = session.get(File, file_id, with_for_update={"read": read}, populate_existing=True)
    if file is None or file.is_deleted != deleted:
        raise ApiError(404, "FILE_NOT_FOUND", "文件不存在")
    return file


def get_version(session: Session, file_id: UUID, version_id: UUID) -> FileVersion:
    version = session.get(FileVersion, version_id)
    if version is None or version.file_id != file_id:
        raise ApiError(404, "VERSION_NOT_FOUND", "文件版本不存在")
    return version


def ensure_unlocked(session: Session, file: File) -> None:
    if file.lock_user_id is not None:
        raise FileLocked(session, file)


def ensure_lock_owner(session: Session, file: File, user: User) -> None:
    if file.lock_user_id is None:
        raise ApiError(409, "CHECKOUT_REQUIRED", "请先检出文件")
    if file.lock_user_id != user.id:
        raise FileLocked(session, file)


def clear_checkout(file: File) -> None:
    file.lock_user_id = None
    file.locked_from_version_id = None
    file.locked_at = None


def file_audit(session: Session, file: File, action: str, actor: User | None, ip: str | None, **detail) -> None:
    write_audit(
        session, action, actor_id=actor.id if actor else None, resource_type="file",
        resource_id=file.id, detail=detail, ip_address=ip,
    )


def check_file_conflict(exc: IntegrityError) -> None:
    if getattr(exc.orig.diag, "constraint_name", None) == "uq_files_folder_name_active":
        raise ApiError(409, "FILE_NAME_CONFLICT", "目录中已存在同名文件") from exc


def commit_file(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        check_file_conflict(exc)
        raise


def queue_document_index(session: Session, file: File, version: FileVersion) -> None:
    if file.extension not in {"pdf", "docx", "doc"} or not rag_auto_index():
        return
    params = {
        "file_id": file.id, "version_id": version.id, "job_key": f"RAG_INDEX:{version.id}",
    }
    session.execute(text("""
        INSERT INTO public.rag_documents (file_id, version_id, index_status)
        VALUES (:file_id, :version_id, 'PENDING')
    """), params)
    session.execute(text("""
        INSERT INTO public.async_jobs (job_type, idempotency_key, payload)
        VALUES ('RAG_INDEX', :job_key,
            jsonb_build_object('file_id', CAST(:file_id AS text), 'version_id', CAST(:version_id AS text)))
    """), params)


@dataclass(frozen=True)
class PublishedVersion:
    version: FileVersion
    parse_status: ParseStatus | None = None
    parse_message: str | None = None


def _inspect_workbook(
    path: Path, version: FileVersion, selected_sheet_name: str | None, confirm_plain_xlsx: bool,
) -> tuple[ParseStatus | None, Workshop | None]:
    try:
        with path.open("rb") as source, checked_workbook(source) as book:
            candidates = candidate_sheet_names(book)
            if candidates:
                if selected_sheet_name not in candidates:
                    raise ApiError(400, "INVALID_SELECTED_SHEET", "请选择一个合法的车间工作表")
                version.selected_sheet_name = selected_sheet_name
                workshop = parse_workshop(source, book, selected_sheet_name)
                validate_workshop_for_sync(workshop)
                return "SUCCESS", workshop
            if selected_sheet_name is not None:
                raise ApiError(400, "INVALID_SELECTED_SHEET", "工作簿中没有该车间工作表")
            if not confirm_plain_xlsx:
                raise ApiError(400, "CONFIRM_PLAIN_XLSX_REQUIRED", "请确认按普通 XLSX 文件保存")
    except WorkbookReadError:
        return "FAILED_MANUAL", None
    return None, None


def publish_version(
    session: Session, file: File, actor: User, ip: str | None, *,
    change_summary: str, source: BinaryIO | None = None, restored: FileVersion | None = None,
    selected_sheet_name: str | None = None, confirm_plain_xlsx: bool = False,
) -> PublishedVersion:
    root = file_storage_dir()
    version = FileVersion(
        id=uuid4(), file_id=file.id, version_num=file.current_version_num + 1,
        based_on_version_id=restored.id if restored else file.locked_from_version_id,
        change_summary=change_summary, uploaded_by=actor.id,
    )
    lock_storage(session, file.id)
    stored = None
    committing = False
    parse_status = None
    workshop = None
    parse_message = None
    try:
        if restored is not None:
            path = blob_path(root, file.id, restored.storage_path)
            if not path.is_file():
                raise ApiError(404, "BLOB_NOT_FOUND", "历史版本内容不存在")
            version.storage_path = restored.storage_path
            version.file_size = restored.file_size
            version.sha256_hash = restored.sha256_hash
            version.selected_sheet_name = restored.selected_sheet_name
        else:
            assert source is not None
            stored = store_blob(root, file.id, version.id, source)
            version.storage_path = stored.path
            version.file_size = stored.size
            version.sha256_hash = stored.sha256
            path = root / stored.path

        if file.extension == "xlsx" or version.selected_sheet_name is not None:
            selection = version.selected_sheet_name if version.selected_sheet_name is not None else selected_sheet_name
            parse_status, workshop = _inspect_workbook(path, version, selection, confirm_plain_xlsx)

        session.flush()  # Insert a first-upload File before FileVersion and the circular FK update.
        session.add(version)
        session.flush()
        audit_detail = {}
        if parse_status is not None:
            parse_status = record_version_diff(session, root, version, file.current_version_id, workshop, parse_status)
        if parse_status == "FAILED_MANUAL":
            parse_message = MANUAL_MESSAGE
            audit_detail["parse_status"] = parse_status
        elif workshop is not None:
            sync_workshop(session, file, version, workshop)
        elif file.extension == "xlsx":
            clear_workshop(session, file.id)
        file.current_version_id = version.id
        file.current_version_num = version.version_num
        clear_checkout(file)
        action = "RESTORE_VERSION" if restored else "UPLOAD_FILE" if version.version_num == 1 else "UPLOAD_VERSION"
        file_audit(session, file, action, actor, ip, version_id=str(version.id),
                   version_num=version.version_num, **audit_detail)
        queue_document_index(session, file, version)
        session.flush()
        committing = True
        session.commit()
    except Exception as exc:
        session.rollback()
        # A connection loss during COMMIT can leave the outcome unknown. Let GC check DB references.
        ambiguous = committing and isinstance(exc, DBAPIError) and exc.connection_invalidated
        if stored is not None and not ambiguous:
            (root / stored.path).unlink(missing_ok=True)
        if isinstance(exc, UploadTooLarge):
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "单文件不能超过 50 MB") from exc
        if isinstance(exc, IntegrityError):
            check_file_conflict(exc)
        raise
    return PublishedVersion(version, parse_status, parse_message)


def purge_file(session: Session, file: File, actor: User | None = None, ip: str | None = None) -> None:
    root = file_storage_dir()
    directory = root / str(file.id)
    staged = root / f".purge-{file.id}"
    lock_storage(session, file.id)
    if backup_protection(session, root).protects(file.id, directory):
        raise ApiError(409, "BACKUP_IN_PROGRESS", "文件正在受备份保护，请稍后重试")

    # Recover an interrupted rename from an earlier uncommitted purge.
    if staged.exists() and directory.exists():
        raise RuntimeError("Both the live and staged file directories exist")
    committing = False
    try:
        params = {"file_id": file.id}
        session.execute(text("""
            DELETE FROM public.async_jobs WHERE job_type = 'RAG_INDEX' AND idempotency_key IN (
                SELECT 'RAG_INDEX:' || id::text FROM public.file_versions WHERE file_id = :file_id
            )
        """), params)
        file.current_version_id = None
        clear_checkout(file)
        session.flush()
        file_audit(session, file, "PERMANENT_DELETE" if actor else "AUTO_PURGE", actor, ip)
        session.delete(file)
        session.flush()  # M0 cascades remove versions, Diff batches/items and SQL/RAG metadata.
        if directory.exists():
            directory.rename(staged)
            sync_directory(root)
        committing = True
        session.commit()
    except Exception as exc:
        ambiguous = committing and isinstance(exc, DBAPIError) and exc.connection_invalidated
        try:
            if not ambiguous and staged.exists() and not directory.exists():
                staged.rename(directory)
                sync_directory(root)
        finally:
            session.rollback()
        raise

    try:
        lock_storage(session, file.id)
        protection = backup_protection(session, root)
        if staged.exists() and not protection.protects(file.id, directory):
            shutil.rmtree(staged)
    except (OSError, DBAPIError):
        # The DB commit succeeded. GC can finish removing the staged directory on the next pass.
        logger.exception("Unable to remove staged file directory %s", staged)
    finally:
        session.rollback()


def purge_expired_files(session: Session) -> int:
    """Run one RECYCLE_PURGE pass, leaving locked or backup-protected files for the next pass."""
    expired = (File.is_deleted.is_(True), File.purge_after <= func.now())
    file_ids = session.scalars(select(File.id).where(*expired)).all()
    session.rollback()
    purged = 0
    for file_id in file_ids:
        file = session.scalar(select(File).where(
            File.id == file_id, *expired,
        ).with_for_update(skip_locked=True))
        if file is None:
            session.rollback()
            continue
        try:
            purge_file(session, file)
            purged += 1
        except ApiError as exc:
            session.rollback()
            if exc.code != "BACKUP_IN_PROGRESS":
                raise
    return purged
