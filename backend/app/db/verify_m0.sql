-- Run with psql as the migration owner on the local M0 database.
\set ON_ERROR_STOP on
BEGIN;

SELECT extname FROM pg_extension
WHERE extname IN ('pgcrypto', 'vector', 'pg_trgm') ORDER BY extname;

DO $$
BEGIN
    IF (SELECT count(*) FROM pg_extension WHERE extname IN ('pgcrypto', 'vector', 'pg_trgm')) <> 3
       OR to_regclass('public.rag_chunks') IS NOT NULL
    THEN
        RAISE EXCEPTION 'Unexpected M0 extension or vector-table state';
    END IF;
END;
$$;

INSERT INTO public.users (username, real_name, password_hash)
VALUES ('m0-' || gen_random_uuid(), 'M0 测试', 'fixture-no-login')
RETURNING id AS owner_id
\gset

INSERT INTO public.folders (name, folder_type, created_by)
VALUES ('M0 fixture', 'GENERAL', :'owner_id')
RETURNING id AS folder_id
\gset

INSERT INTO public.files (folder_id, filename, extension, is_deleted, created_by)
VALUES
    (:'folder_id', 'm0-active', 'xlsx', FALSE, :'owner_id'),
    (:'folder_id', 'm0-active', 'xlsx', TRUE, :'owner_id'),
    (:'folder_id', 'm0-other-dept', 'xlsx', FALSE, :'owner_id');

INSERT INTO public.file_versions (
    file_id, version_num, storage_path, file_size, sha256_hash, change_summary, uploaded_by
)
SELECT f.id, n, '/m0-fixture/' || f.id || '/' || n, 0, repeat('0', 64), 'fixture', :'owner_id'
FROM public.files AS f
CROSS JOIN generate_series(1, 2) AS n
WHERE f.folder_id = :'folder_id';

UPDATE public.files AS f
SET current_version_id = v.id, current_version_num = v.version_num
FROM public.file_versions AS v
WHERE v.file_id = f.id AND v.version_num = 2 AND f.folder_id = :'folder_id';

INSERT INTO public.style_sheets (
    file_id, version_id, version_num, style_folder_code, sheet_name, department_id
)
SELECT f.id, v.id, v.version_num, f.folder_id::text, '车间',
       CASE WHEN f.filename = 'm0-other-dept' THEN 'test' ELSE 'ie' END
FROM public.files AS f
JOIN public.file_versions AS v ON v.file_id = f.id AND v.version_num = 1
WHERE f.folder_id = :'folder_id';

INSERT INTO public.style_operations (style_sheet_id, row_index, op_no)
SELECT id, 13, '1' FROM public.style_sheets WHERE style_folder_code = :'folder_id';

SELECT set_config('ie_m0_test.folder_id', :'folder_id', true);
SET LOCAL ROLE ie_readonly;

SELECT current_user;
SELECT filename, version_num FROM public.v_active_style_sheets WHERE style_folder_code = :'folder_id';
SELECT filename, version_num, row_index, op_no
FROM public.v_active_style_operations WHERE style_folder_code = :'folder_id';

DO $$
DECLARE
    fixture_code text := current_setting('ie_m0_test.folder_id');
    relation_name text;
BEGIN
    IF current_user <> 'ie_readonly'
       OR (SELECT count(*) FROM public.v_active_style_sheets WHERE style_folder_code = fixture_code) <> 1
       OR (SELECT count(*) FROM public.v_active_style_operations WHERE style_folder_code = fixture_code) <> 1
       OR NOT EXISTS (
           SELECT FROM public.v_active_style_operations
           WHERE style_folder_code = fixture_code AND filename = 'm0-active'
             AND version_num = 1 AND row_index = 13 AND op_no = '1'
       )
    THEN
        RAISE EXCEPTION 'Controlled view visibility or last-valid-version behavior is incorrect';
    END IF;

    FOREACH relation_name IN ARRAY ARRAY['users', 'files', 'style_sheets'] LOOP
        BEGIN
            EXECUTE format('SELECT * FROM public.%I LIMIT 1', relation_name);
            RAISE EXCEPTION 'Direct SELECT unexpectedly allowed on %', relation_name;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE 'Direct SELECT on % denied (SQLSTATE %)', relation_name, SQLSTATE;
        END;
    END LOOP;

    BEGIN
        INSERT INTO public.users (username, real_name, password_hash)
        VALUES ('m0-insert-' || gen_random_uuid(), 'M0 测试', 'fixture-no-login');
        RAISE EXCEPTION 'Direct INSERT unexpectedly allowed on users';
    EXCEPTION WHEN insufficient_privilege THEN
        RAISE NOTICE 'INSERT on users denied (SQLSTATE %)', SQLSTATE;
    END;

    IF has_table_privilege('public.v_active_style_sheets', 'INSERT, UPDATE, DELETE')
       OR has_table_privilege('public.v_active_style_operations', 'INSERT, UPDATE, DELETE')
    THEN
        RAISE EXCEPTION 'A controlled view has write privileges';
    END IF;
END;
$$;

ROLLBACK;
