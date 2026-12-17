CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE public.users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username VARCHAR(64) UNIQUE NOT NULL,
    real_name VARCHAR(64) NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    must_change_password BOOLEAN NOT NULL DEFAULT TRUE,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    token_version INTEGER NOT NULL DEFAULT 1,
    department_id VARCHAR(32) NOT NULL DEFAULT 'ie',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.user_permissions (
    user_id UUID PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
    can_view_file BOOLEAN NOT NULL DEFAULT TRUE,
    can_download_file BOOLEAN NOT NULL DEFAULT TRUE,
    can_upload_file BOOLEAN NOT NULL DEFAULT FALSE,
    can_upload_version BOOLEAN NOT NULL DEFAULT FALSE,
    can_create_folder BOOLEAN NOT NULL DEFAULT FALSE,
    can_rename_move BOOLEAN NOT NULL DEFAULT FALSE,
    can_delete_file BOOLEAN NOT NULL DEFAULT FALSE,
    can_view_history BOOLEAN NOT NULL DEFAULT TRUE,
    can_restore_version BOOLEAN NOT NULL DEFAULT FALSE,
    can_query_ai BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE public.permission_change_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    operator_id UUID REFERENCES public.users(id),
    target_user_id UUID REFERENCES public.users(id),
    before_permissions JSONB NOT NULL,
    after_permissions JSONB NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,
    action VARCHAR(64) NOT NULL,
    resource_type VARCHAR(32),
    resource_id UUID,
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip_address VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_audit_created_at ON public.audit_logs (created_at DESC);
CREATE INDEX idx_audit_action ON public.audit_logs (action);

CREATE TABLE public.folders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_id UUID REFERENCES public.folders(id),
    name VARCHAR(128) NOT NULL,
    folder_type VARCHAR(24) NOT NULL,
    style_code VARCHAR(64),
    department_id VARCHAR(32) NOT NULL DEFAULT 'ie',
    created_by UUID REFERENCES public.users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_folders_parent_name UNIQUE (parent_id, name),
    CONSTRAINT ck_folders_type
        CHECK (folder_type IN ('ROOT', 'STYLE_ROOT', 'SUBFOLDER', 'GENERAL'))
);

CREATE TABLE public.files (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    folder_id UUID NOT NULL REFERENCES public.folders(id),
    filename VARCHAR(255) NOT NULL,
    extension VARCHAR(32) NOT NULL,
    current_version_id UUID,
    current_version_num INTEGER NOT NULL DEFAULT 0,
    lock_user_id UUID REFERENCES public.users(id),
    locked_from_version_id UUID,
    locked_at TIMESTAMPTZ,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    deleted_at TIMESTAMPTZ,
    deleted_by UUID REFERENCES public.users(id),
    purge_after TIMESTAMPTZ,
    department_id VARCHAR(32) NOT NULL DEFAULT 'ie',
    created_by UUID REFERENCES public.users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX uq_files_folder_name_active
    ON public.files (folder_id, filename) WHERE is_deleted = FALSE;

CREATE TABLE public.file_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_id UUID NOT NULL REFERENCES public.files(id) ON DELETE CASCADE,
    version_num INTEGER NOT NULL,
    based_on_version_id UUID REFERENCES public.file_versions(id),
    storage_path TEXT NOT NULL,
    file_size BIGINT NOT NULL,
    sha256_hash CHAR(64) NOT NULL,
    change_summary TEXT NOT NULL,
    selected_sheet_name VARCHAR(128),
    uploaded_by UUID NOT NULL REFERENCES public.users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_file_versions_file_version UNIQUE (file_id, version_num)
);

ALTER TABLE public.files
    ADD CONSTRAINT fk_files_current_version
        FOREIGN KEY (current_version_id) REFERENCES public.file_versions(id),
    ADD CONSTRAINT fk_files_locked_from_version
        FOREIGN KEY (locked_from_version_id) REFERENCES public.file_versions(id);

CREATE TABLE public.excel_diff_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_id UUID REFERENCES public.files(id) ON DELETE CASCADE,
    from_version_id UUID REFERENCES public.file_versions(id),
    to_version_id UUID NOT NULL REFERENCES public.file_versions(id),
    sheet_name VARCHAR(128) NOT NULL,
    workshop_gtm_before NUMERIC(12,4),
    workshop_gtm_after NUMERIC(12,4),
    total_gtm_before NUMERIC(12,4),
    total_gtm_after NUMERIC(12,4),
    needs_manual_confirm_count INTEGER NOT NULL DEFAULT 0,
    parse_status VARCHAR(24) NOT NULL,
    parse_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_excel_diff_batches_parse_status
        CHECK (parse_status IN ('SUCCESS', 'FAILED_MANUAL'))
);

CREATE TABLE public.excel_diff_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id UUID NOT NULL REFERENCES public.excel_diff_batches(id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    op_no VARCHAR(32),
    part_name VARCHAR(128),
    work_type VARCHAR(64),
    op_name TEXT,
    field_name VARCHAR(64) NOT NULL,
    change_type VARCHAR(32) NOT NULL,
    old_value TEXT,
    new_value TEXT,
    reason TEXT,
    is_confirmed BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by UUID REFERENCES public.users(id),
    updated_at TIMESTAMPTZ,
    CONSTRAINT ck_excel_diff_items_change_type
        CHECK (change_type IN ('ADD', 'MODIFY', 'DELETE', 'SUSPECT_OP_NO_CHANGE', 'MANUAL_CHECK'))
);

CREATE TABLE public.style_sheets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_id UUID UNIQUE NOT NULL REFERENCES public.files(id) ON DELETE CASCADE,
    version_id UUID NOT NULL REFERENCES public.file_versions(id),
    version_num INTEGER NOT NULL,
    style_folder_code VARCHAR(64) NOT NULL,
    customer_style_code VARCHAR(64),
    customer_name VARCHAR(128),
    style_desc VARCHAR(255),
    prod_group VARCHAR(128),
    merchandiser VARCHAR(64),
    workshop_gtm NUMERIC(12,4),
    total_gtm NUMERIC(12,4),
    sheet_name VARCHAR(128) NOT NULL,
    department_id VARCHAR(32) NOT NULL DEFAULT 'ie',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.style_operations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    style_sheet_id UUID NOT NULL REFERENCES public.style_sheets(id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    op_no VARCHAR(32),
    part_name VARCHAR(128),
    work_type VARCHAR(64),
    op_name TEXT,
    val_f NUMERIC(12,4),
    val_g NUMERIC(12,4),
    machine VARCHAR(128),
    level VARCHAR(32),
    std_time NUMERIC(12,4),
    sec_time NUMERIC(12,4),
    score NUMERIC(12,4),
    limit_qty VARCHAR(64),
    cancel_qty VARCHAR(64),
    machine_category VARCHAR(64),
    adj_1 VARCHAR(64),
    adj_2 VARCHAR(64),
    adj_3 VARCHAR(64),
    adj_4 VARCHAR(64)
);

CREATE TABLE public.rag_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_id UUID NOT NULL REFERENCES public.files(id) ON DELETE CASCADE,
    version_id UUID UNIQUE NOT NULL REFERENCES public.file_versions(id),
    index_status VARCHAR(24) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    indexed_at TIMESTAMPTZ,
    CONSTRAINT ck_rag_documents_index_status
        CHECK (index_status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED'))
);

CREATE TABLE public.async_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_type VARCHAR(32) NOT NULL,
    idempotency_key VARCHAR(128) UNIQUE NOT NULL,
    claim_token UUID,
    payload JSONB NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'PENDING',
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    error_log TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    CONSTRAINT ck_async_jobs_type CHECK (job_type IN ('RAG_INDEX', 'BACKUP', 'RECYCLE_PURGE')),
    CONSTRAINT ck_async_jobs_status CHECK (status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED'))
);

CREATE TABLE public.backup_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id VARCHAR(64) UNIQUE NOT NULL,
    snapshot_ts TIMESTAMPTZ NOT NULL,
    backup_type VARCHAR(24) NOT NULL,
    status VARCHAR(24) NOT NULL,
    protection_manifest JSONB NOT NULL DEFAULT '[]'::jsonb,
    db_backup_path TEXT,
    files_backup_path TEXT,
    size_bytes BIGINT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_backup_records_status
        CHECK (status IN ('PREPARING', 'RUNNING', 'READY_FOR_RESTORE', 'FAILED'))
);
