from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger, Boolean, CHAR, CheckConstraint, DateTime, ForeignKey, Index, Numeric, String,
    Text, UniqueConstraint, Uuid, cast, false, func, text, true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from app.core.config import EMBEDDING_DIM


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "public"}

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    username: Mapped[str] = mapped_column(String(64), unique=True)
    real_name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(Text)
    is_admin: Mapped[bool] = mapped_column(server_default=false())
    must_change_password: Mapped[bool] = mapped_column(server_default=true())
    failed_login_attempts: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(server_default=true())
    token_version: Mapped[int] = mapped_column(server_default=text("1"))
    department_id: Mapped[str] = mapped_column(String(32), server_default=text("'ie'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )


class UserPermissions(Base):
    __tablename__ = "user_permissions"
    __table_args__ = {"schema": "public"}

    user_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", ondelete="CASCADE"), primary_key=True)
    can_view_file: Mapped[bool] = mapped_column(Boolean, server_default=true())
    can_download_file: Mapped[bool] = mapped_column(Boolean, server_default=true())
    can_upload_file: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_upload_version: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_create_folder: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_rename_move: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_delete_file: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_view_history: Mapped[bool] = mapped_column(Boolean, server_default=true())
    can_restore_version: Mapped[bool] = mapped_column(Boolean, server_default=false())
    can_query_ai: Mapped[bool] = mapped_column(Boolean, server_default=true())


class PermissionChangeLog(Base):
    __tablename__ = "permission_change_logs"
    __table_args__ = {"schema": "public"}

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    operator_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    target_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    before_permissions: Mapped[dict[str, bool]] = mapped_column(JSONB)
    after_permissions: Mapped[dict[str, bool]] = mapped_column(JSONB)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = {"schema": "public"}

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    user_id: Mapped[UUID | None]
    action: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str | None] = mapped_column(String(32))
    resource_id: Mapped[UUID | None]
    detail: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Folder(Base):
    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("parent_id", "name", name="uq_folders_parent_name"),
        CheckConstraint("folder_type IN ('ROOT', 'STYLE_ROOT', 'SUBFOLDER', 'GENERAL')", name="ck_folders_type"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.folders.id"))
    name: Mapped[str] = mapped_column(String(128))
    folder_type: Mapped[str] = mapped_column(String(24))
    style_code: Mapped[str | None] = mapped_column(String(64))
    department_id: Mapped[str] = mapped_column(String(32), server_default=text("'ie'"))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class File(Base):
    __tablename__ = "files"
    __table_args__ = (
        Index("uq_files_folder_name_active", "folder_id", "filename", unique=True, postgresql_where=text("is_deleted = FALSE")),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("public.folders.id"))
    filename: Mapped[str] = mapped_column(String(255))
    extension: Mapped[str] = mapped_column(String(32))
    current_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.file_versions.id", name="fk_files_current_version", use_alter=True),
    )
    current_version_num: Mapped[int] = mapped_column(server_default=text("0"))
    lock_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    locked_from_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.file_versions.id", name="fk_files_locked_from_version", use_alter=True),
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_deleted: Mapped[bool] = mapped_column(server_default=false())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    department_id: Mapped[str] = mapped_column(String(32), server_default=text("'ie'"))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FileVersion(Base):
    __tablename__ = "file_versions"
    __table_args__ = (
        UniqueConstraint("file_id", "version_num", name="uq_file_versions_file_version"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    file_id: Mapped[UUID] = mapped_column(ForeignKey("public.files.id", ondelete="CASCADE"))
    version_num: Mapped[int]
    based_on_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.file_versions.id"))
    storage_path: Mapped[str] = mapped_column(Text)
    file_size: Mapped[int] = mapped_column(BigInteger)
    sha256_hash: Mapped[str] = mapped_column(CHAR(64))
    change_summary: Mapped[str] = mapped_column(Text)
    selected_sheet_name: Mapped[str | None] = mapped_column(String(128))
    uploaded_by: Mapped[UUID] = mapped_column(ForeignKey("public.users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExcelDiffBatch(Base):
    __tablename__ = "excel_diff_batches"
    __table_args__ = (
        CheckConstraint("parse_status IN ('SUCCESS', 'FAILED_MANUAL')", name="ck_excel_diff_batches_parse_status"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    file_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.files.id", ondelete="CASCADE"))
    from_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.file_versions.id"))
    to_version_id: Mapped[UUID] = mapped_column(ForeignKey("public.file_versions.id"))
    sheet_name: Mapped[str] = mapped_column(String(128))
    workshop_gtm_before: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    workshop_gtm_after: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    total_gtm_before: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    total_gtm_after: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    needs_manual_confirm_count: Mapped[int] = mapped_column(server_default=text("0"))
    parse_status: Mapped[str] = mapped_column(String(24))
    parse_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExcelDiffItem(Base):
    __tablename__ = "excel_diff_items"
    __table_args__ = (
        CheckConstraint(
            "change_type IN ('ADD', 'MODIFY', 'DELETE', 'SUSPECT_OP_NO_CHANGE', 'MANUAL_CHECK')",
            name="ck_excel_diff_items_change_type",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("public.excel_diff_batches.id", ondelete="CASCADE"))
    row_index: Mapped[int]
    op_no: Mapped[str | None] = mapped_column(String(32))
    part_name: Mapped[str | None] = mapped_column(String(128))
    work_type: Mapped[str | None] = mapped_column(String(64))
    op_name: Mapped[str | None] = mapped_column(Text)
    field_name: Mapped[str] = mapped_column(String(64))
    change_type: Mapped[str] = mapped_column(String(32))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    is_confirmed: Mapped[bool] = mapped_column(server_default=true())
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("public.users.id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StyleSheet(Base):
    __tablename__ = "style_sheets"
    __table_args__ = {"schema": "public"}

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    file_id: Mapped[UUID] = mapped_column(ForeignKey("public.files.id", ondelete="CASCADE"), unique=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("public.file_versions.id"))
    version_num: Mapped[int]
    style_folder_code: Mapped[str] = mapped_column(String(64))
    customer_style_code: Mapped[str | None] = mapped_column(String(64))
    customer_name: Mapped[str | None] = mapped_column(String(128))
    style_desc: Mapped[str | None] = mapped_column(String(255))
    prod_group: Mapped[str | None] = mapped_column(String(128))
    merchandiser: Mapped[str | None] = mapped_column(String(64))
    workshop_gtm: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    total_gtm: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    sheet_name: Mapped[str] = mapped_column(String(128))
    department_id: Mapped[str] = mapped_column(String(32), server_default=text("'ie'"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StyleOperation(Base):
    __tablename__ = "style_operations"
    __table_args__ = {"schema": "public"}

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    style_sheet_id: Mapped[UUID] = mapped_column(ForeignKey("public.style_sheets.id", ondelete="CASCADE"))
    row_index: Mapped[int]
    op_no: Mapped[str | None] = mapped_column(String(32))
    part_name: Mapped[str | None] = mapped_column(String(128))
    work_type: Mapped[str | None] = mapped_column(String(64))
    op_name: Mapped[str | None] = mapped_column(Text)
    val_f: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    val_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    machine: Mapped[str | None] = mapped_column(String(128))
    level: Mapped[str | None] = mapped_column(String(32))
    std_time: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    sec_time: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    score: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    limit_qty: Mapped[str | None] = mapped_column(String(64))
    cancel_qty: Mapped[str | None] = mapped_column(String(64))
    machine_category: Mapped[str | None] = mapped_column(String(64))
    adj_1: Mapped[str | None] = mapped_column(String(64))
    adj_2: Mapped[str | None] = mapped_column(String(64))
    adj_3: Mapped[str | None] = mapped_column(String(64))
    adj_4: Mapped[str | None] = mapped_column(String(64))


class BackupRecord(Base):
    __tablename__ = "backup_records"
    __table_args__ = (
        CheckConstraint("status IN ('PREPARING', 'RUNNING', 'READY_FOR_RESTORE', 'FAILED')", name="ck_backup_records_status"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    batch_id: Mapped[str] = mapped_column(String(64), unique=True)
    snapshot_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    backup_type: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    protection_manifest: Mapped[list[dict]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    db_backup_path: Mapped[str | None] = mapped_column(Text)
    files_backup_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RagDocument(Base):
    __tablename__ = "rag_documents"
    __table_args__ = (
        CheckConstraint(
            "index_status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED')", name="ck_rag_documents_index_status",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    file_id: Mapped[UUID] = mapped_column(ForeignKey("public.files.id", ondelete="CASCADE"))
    version_id: Mapped[UUID] = mapped_column(ForeignKey("public.file_versions.id"), unique=True)
    index_status: Mapped[str] = mapped_column(String(24))
    is_active: Mapped[bool] = mapped_column(server_default=false())
    chunk_count: Mapped[int] = mapped_column(server_default=text("0"))
    error_message: Mapped[str | None] = mapped_column(Text)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmbeddingVector(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw):
        return f"vector({EMBEDDING_DIM})"

    def bind_expression(self, bindvalue):
        return cast(bindvalue, self)

    def bind_processor(self, dialect):
        return lambda values: None if values is None else str(values)

    def result_processor(self, dialect, coltype):
        return lambda value: None if value is None else [float(item) for item in value[1:-1].split(",")]


class RagChunk(Base):
    __tablename__ = "rag_chunks"
    __table_args__ = (
        UniqueConstraint("rag_doc_id", "chunk_index", name="uq_rag_chunks_doc_index"),
        Index(
            "idx_rag_chunks_active_vec", "embedding", postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"}, postgresql_where=text("is_active = TRUE"),
        ),
        Index(
            "idx_rag_chunks_active_trgm", "content", postgresql_using="gin",
            postgresql_ops={"content": "gin_trgm_ops"}, postgresql_where=text("is_active = TRUE"),
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    rag_doc_id: Mapped[UUID] = mapped_column(ForeignKey("public.rag_documents.id", ondelete="CASCADE"))
    file_id: Mapped[UUID]
    version_id: Mapped[UUID]
    version_num: Mapped[int]
    filename: Mapped[str] = mapped_column(String(255))
    page_number: Mapped[int | None]
    section_title: Mapped[str | None] = mapped_column(String(255))
    chunk_index: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(EmbeddingVector())
    is_active: Mapped[bool] = mapped_column(server_default=false())
    department_id: Mapped[str] = mapped_column(String(32), server_default=text("'ie'"))


class AsyncJob(Base):
    __tablename__ = "async_jobs"
    __table_args__ = (
        CheckConstraint("job_type IN ('RAG_INDEX', 'BACKUP', 'RECYCLE_PURGE')", name="ck_async_jobs_type"),
        CheckConstraint("status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED')", name="ck_async_jobs_status"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    job_type: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    claim_token: Mapped[UUID | None]
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(24), server_default=text("'PENDING'"))
    retry_count: Mapped[int] = mapped_column(server_default=text("0"))
    max_retries: Mapped[int] = mapped_column(server_default=text("3"))
    error_log: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
