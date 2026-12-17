"""Create the frozen V1.5 M0 schema and controlled query views."""

from pathlib import Path

from alembic import context, op

revision = "0001_m0"
down_revision = None
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent


def upgrade() -> None:
    for filename in ("m0_schema.sql", "ie_readonly.sql"):
        sql = (SQL_DIR / filename).read_text(encoding="utf-8")
        if context.is_offline_mode():
            op.execute(sql.rstrip().removesuffix(";"))
        else:
            op.get_bind().exec_driver_sql(sql, execution_options={"no_parameters": True})


def downgrade() -> None:
    op.execute("DROP VIEW public.v_active_style_operations")
    op.execute("DROP VIEW public.v_active_style_sheets")
    op.execute("ALTER TABLE public.files DROP CONSTRAINT fk_files_current_version")
    op.execute("ALTER TABLE public.files DROP CONSTRAINT fk_files_locked_from_version")
    for table in (
        "backup_records",
        "async_jobs",
        "rag_documents",
        "style_operations",
        "style_sheets",
        "excel_diff_items",
        "excel_diff_batches",
        "file_versions",
        "files",
        "folders",
        "audit_logs",
        "permission_change_logs",
        "user_permissions",
        "users",
    ):
        op.execute(f"DROP TABLE public.{table}")

    # Extensions and the cluster-wide role may be shared with other migrations/databases.
