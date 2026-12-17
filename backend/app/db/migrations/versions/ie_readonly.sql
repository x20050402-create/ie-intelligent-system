CREATE VIEW public.v_active_style_sheets AS
SELECT
    s.id AS style_sheet_id,
    s.file_id,
    s.version_id,
    f.filename,
    s.version_num,
    s.style_folder_code,
    s.customer_style_code,
    s.customer_name,
    s.style_desc,
    s.prod_group,
    s.merchandiser,
    s.workshop_gtm,
    s.total_gtm,
    s.sheet_name,
    s.updated_at
FROM public.style_sheets AS s
JOIN public.files AS f ON f.id = s.file_id
WHERE f.is_deleted = FALSE AND s.department_id = 'ie';

CREATE VIEW public.v_active_style_operations AS
SELECT
    v.style_sheet_id,
    v.file_id,
    v.version_id,
    v.style_folder_code,
    v.filename,
    v.version_num,
    o.row_index,
    o.op_no,
    o.part_name,
    o.work_type,
    o.op_name,
    o.val_f,
    o.val_g,
    o.machine,
    o.level,
    o.std_time,
    o.sec_time,
    o.score,
    o.limit_qty,
    o.cancel_qty,
    o.machine_category,
    o.adj_1,
    o.adj_2,
    o.adj_3,
    o.adj_4
FROM public.style_operations AS o
JOIN public.v_active_style_sheets AS v ON v.style_sheet_id = o.style_sheet_id;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ie_readonly') THEN
        -- A password may be provisioned separately when a client needs to log in.
        CREATE ROLE ie_readonly LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ELSIF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'ie_readonly'
          AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit)
    ) OR EXISTS (
        SELECT FROM pg_auth_members
        WHERE member = 'ie_readonly'::regrole
    ) THEN
        RAISE EXCEPTION 'Existing ie_readonly role has incompatible privileges or memberships';
    END IF;
END;
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC, ie_readonly;
GRANT USAGE ON SCHEMA public TO ie_readonly;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM ie_readonly;
REVOKE ALL ON TABLE
    public.users, public.user_permissions, public.permission_change_logs, public.audit_logs,
    public.folders, public.files, public.file_versions, public.excel_diff_batches,
    public.excel_diff_items, public.style_sheets, public.style_operations, public.rag_documents,
    public.async_jobs, public.backup_records, public.v_active_style_sheets,
    public.v_active_style_operations
FROM PUBLIC;
GRANT SELECT ON public.v_active_style_sheets, public.v_active_style_operations TO ie_readonly;
