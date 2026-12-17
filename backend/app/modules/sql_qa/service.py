import re
from datetime import datetime, timezone

from sqlalchemy import Uuid, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.auth import check_account, effective_permissions
from app.core.config import ReadonlyDatabaseConfigurationError
from app.core.errors import ApiError
from app.db.models import User
from app.db.session import readonly_transaction
from app.modules.sql_qa.guard import QueryPlan, UnsafeSQL, plan_query
from app.modules.sql_qa.schemas import SHEETS, SOURCE_COLUMNS, VIEW_COLUMNS, SQLResult, SQLSource
from app.providers.base import BaseLLMProvider, ProviderError
from app.providers.factory import create_llm_provider


SCHEMA_PROMPT = "\n".join(
    f"{view}（" + "，".join(f"{field}={description}" for field, description in columns.items()) + "）"
    for view, columns in VIEW_COLUMNS.items()
)
SYSTEM_PROMPT = f"""你将服装 IE 业务问题转为 PostgreSQL SQL。仅输出一条 SELECT SQL，不要任何解释或 Markdown 之外的文字。
仅允许使用以下视图及列，可以按 style_sheet_id 关联两张视图：
{SCHEMA_PROMPT}

重要规则：
1. style_sheet_id、file_id、version_id 都是内部 UUID，严禁拿它们与款号字符串（如 'SS27 DEMO-01'）比较！
2. 按款号查询必须筛选 style_folder_code（或 v_active_style_sheets.customer_style_code）。款号格式含空格（如 'SS27 DEMO-01'、'BRAND-A S5 001'），优先用 style_folder_code ILIKE '%款号数字%'（例如 style_folder_code ILIKE '%DEMO-01%'）以免空格或前导零差异漏查。
3. 查询“用时最长/工时最高/最低”时，使用 sec_time（工时秒）或 std_time（标准工时），并务必加 WHERE sec_time IS NOT NULL（或 std_time IS NOT NULL）与 ORDER BY sec_time DESC。
4. 严格只筛选用户问题里实际提到的条件，严禁抄写示例里的具体词汇：
   - 若用户按工序或部位词查询，同时匹配 (op_name ILIKE '%词%' OR part_name ILIKE '%词%')；
   - 若用户按设备查询，同时匹配 (machine ILIKE '%设备%' OR machine_category ILIKE '%设备%')；
   - 返回列优先包含 op_no, part_name, work_type, op_name, machine, sec_time。
5. 关于 LIMIT：只有用户明确要求“最长/最高/前 N 道”时才写 LIMIT 1 或 LIMIT N；当用户问“有哪几道 / 有哪些 / 列出全部”时，不要写 LIMIT（系统自动兜底 LIMIT 200 以保证结果完整）。
6. 支持 WHERE、带 ON 的内连接或左连接、GROUP BY、HAVING、ORDER BY、LIMIT，以及 COUNT/SUM/AVG/MIN/MAX。不得使用子查询、CTE、窗口函数或其他表。输出列名须唯一。

示例 1（查某款用时最长的工序）：
SELECT op_no, part_name, work_type, op_name, machine, sec_time, std_time FROM v_active_style_operations WHERE style_folder_code ILIKE '%款号%' AND sec_time IS NOT NULL ORDER BY sec_time DESC LIMIT 5;
示例 2（查某款包含某工序/部位词的工序，必须同时查 op_name 和 part_name，不加小 LIMIT）：
SELECT op_no, part_name, work_type, op_name, machine, sec_time FROM v_active_style_operations WHERE style_folder_code ILIKE '%款号%' AND (op_name ILIKE '%关键词%' OR part_name ILIKE '%关键词%') ORDER BY row_index;
示例 3（查某款指定设备的全部工序，不加小 LIMIT）：
SELECT op_no, part_name, work_type, op_name, machine, sec_time FROM v_active_style_operations WHERE style_folder_code ILIKE '%款号%' AND (machine ILIKE '%设备名%' OR machine_category ILIKE '%设备名%') ORDER BY row_index;
示例 4（统计各部位工序数量）：
SELECT part_name, COUNT(*) AS operation_count FROM v_active_style_operations GROUP BY part_name HAVING COUNT(*) > 1 ORDER BY operation_count DESC LIMIT 10;

问题无法依据这些列回答时，仅输出“无法查询”。
"""
SQL_BLOCK = re.compile(r"```(?:sql|postgresql)?\s*\n(.*?)\n```", flags=re.IGNORECASE | re.DOTALL)
LOOKUP_SOURCES = text(f"""
    SELECT {", ".join(SOURCE_COLUMNS)}
    FROM public.{SHEETS}
    WHERE file_id = ANY(:file_ids)
    ORDER BY file_id
""").bindparams(bindparam("file_ids", type_=ARRAY(Uuid())))


def _execute_plan(plan: QueryPlan) -> SQLResult:
    with readonly_transaction() as connection:
        main = connection.exec_driver_sql(plan.sql, execution_options={"no_parameters": True})
        public_count = len(main.keys()) - len(plan.metadata_columns) - plan.lineage_columns
        keys = list(main.keys())[:public_count]
        if len(set(keys)) != len(keys):
            raise UnsafeSQL("SELECT 输出列必须有不同的名称")
        rows = []
        file_ids = set()
        for row in main:
            public = dict(zip(keys, row[:public_count], strict=True))
            metadata = dict(zip(plan.metadata_columns, row[public_count:-plan.lineage_columns], strict=True))
            if any(key in public and public[key] != value for key, value in metadata.items()):
                raise UnsafeSQL("请为与溯源字段同名的 SELECT 列指定不同别名")
            public.update(metadata)
            rows.append(public)
            # Aggregates carry the contributing file IDs of the groups that
            # survived HAVING, ordering and LIMIT in the actual main result.
            for lineage in row[-plan.lineage_columns:]:
                if plan.aggregated:
                    file_ids.update(file_id for file_id in (lineage or ()) if file_id is not None)
                elif lineage is not None:
                    file_ids.add(lineage)
        sources = [
            SQLSource(**source) for source in connection.execute(
                LOOKUP_SOURCES, {"file_ids": sorted(file_ids)},
            ).mappings()
        ] if file_ids else []
    return SQLResult(sql_executed=plan.sql, sql_rows=rows, sql_sources=sources)


def query_workshop(
    session: Session, user: User, question: str, *,
    provider: BaseLLMProvider | None = None, local_only: bool = False, ip_address: str | None = None,
) -> SQLResult:
    """Query evidence for an authenticated user. The caller owns the audit transaction."""
    check_account(user, datetime.now(timezone.utc))
    if user.must_change_password:
        raise ApiError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改临时密码")
    permissions = effective_permissions(session, user)
    if not (permissions["can_query_ai"] and permissions["can_view_file"]):
        raise ApiError(403, "PERMISSION_DENIED", "未获得 AI 查询和查看文件权限")
    question = question.strip()
    if not question or len(question) > 4000:
        raise ApiError(400, "INVALID_QUESTION", "请输入 1 至 4000 字的查询问题")

    try:
        provider = create_llm_provider() if provider is None else provider
        completion = provider.chat_completion([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ], local_only=local_only).strip()
    except ProviderError:
        raise ApiError(503, "SQL_MODEL_UNAVAILABLE", "SQL 查询模型暂不可用") from None

    fenced = SQL_BLOCK.fullmatch(completion)
    try:
        result = _execute_plan(plan_query(fenced[1] if fenced else completion))
    except UnsafeSQL:
        raise ApiError(422, "SQL_QUERY_REJECTED", "无法生成符合查询规则的 SQL，请调整问题") from None
    except ReadonlyDatabaseConfigurationError:
        raise ApiError(503, "SQL_QUERY_UNAVAILABLE", "只读查询服务暂未配置") from None
    except SQLAlchemyError as exc:
        state = getattr(getattr(exc, "orig", None), "sqlstate", None)
        if state == "57014":
            raise ApiError(504, "SQL_QUERY_TIMEOUT", "查询超时，请缩小查询范围") from None
        if state in {
            "22P02", "22012", "22003", "42803", "42804", "42883", "42702", "42703", "42601",
        }:
            raise ApiError(422, "SQL_QUERY_REJECTED", "无法执行生成的 SQL，请调整问题") from None
        raise ApiError(503, "SQL_QUERY_UNAVAILABLE", "只读查询服务暂不可用") from None

    write_audit(
        session, "NL2SQL_QUERY", actor_id=user.id, resource_type="sql_query", ip_address=ip_address,
        detail={"row_count": len(result.sql_rows), "source_count": len(result.sql_sources)},
    )
    return result
