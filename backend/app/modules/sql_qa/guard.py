from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.modules.sql_qa.schemas import OPERATIONS, ROW_COLUMNS, SOURCE_COLUMNS, VIEW_COLUMNS


MAX_ROWS = 200
MAX_SQL_LENGTH = 8000
MAX_AST_NODES = 400
INTERNAL_PREFIX = "_ie_src_"
AGGREGATES = {"Count", "Sum", "Avg", "Min", "Max"}
ALLOWED_NODES = AGGREGATES | {
    "Select", "From", "Table", "TableAlias", "Join", "Column", "Identifier", "Star", "Alias",
    "Where", "Group", "Having", "Order", "Ordered", "Limit", "Offset", "Distinct",
    "Literal", "Null", "Boolean", "Paren", "And", "Or", "Not", "Is", "In", "Between",
    "EQ", "NEQ", "GT", "GTE", "LT", "LTE", "Like", "ILike", "Add", "Sub", "Mul", "Div",
    "Mod", "Neg", "Case", "If", "Coalesce", "Lower", "Upper", "Round", "Abs",
}


class UnsafeSQL(ValueError):
    """The SQL cannot be executed through the controlled query service."""


@dataclass(frozen=True)
class QueryPlan:
    sql: str
    metadata_columns: tuple[str, ...]
    lineage_columns: int
    aggregated: bool


def _literal_integer(value: exp.Expression) -> int:
    if not isinstance(value, exp.Literal) or not value.is_int or not value.this.isascii():
        raise UnsafeSQL("LIMIT 和 OFFSET 必须是非负整数字面量")
    digits = value.this.lstrip("0") or "0"
    if not digits.isdecimal() or len(digits) > 19 or int(digits) > 2**63 - 1:
        raise UnsafeSQL("LIMIT 和 OFFSET 必须是非负整数字面量")
    return int(digits)


def _parse_select(sql: str) -> exp.Select:
    if not sql.strip() or len(sql) > MAX_SQL_LENGTH:
        raise UnsafeSQL("SQL 为空或超出长度上限")
    try:
        statements = sqlglot.parse(sql, read="postgres")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise UnsafeSQL("仅允许一条 SELECT")
        query = statements[0]
        nodes = list(query.walk())
    except (SqlglotError, RecursionError):
        raise UnsafeSQL("无法解析 SQL") from None
    for node in nodes:
        if type(node).__name__ not in ALLOWED_NODES or (node is not query and isinstance(node, exp.Select)):
            raise UnsafeSQL("SQL 含有未授权的语法")
        if isinstance(node, exp.Star) and any(node.args.values()):
            raise UnsafeSQL("星号只能直接引用全部受控列")
        if isinstance(node, exp.Identifier):
            if not node.quoted:
                node.set("this", node.name.lower())
            if node.name.startswith(INTERNAL_PREFIX) or len(node.name.encode("utf-8")) > 63:
                raise UnsafeSQL("SQL 标识符无效")
            node.set("quoted", True)
    if len(nodes) > MAX_AST_NODES:
        raise UnsafeSQL("SQL 超出复杂度上限")
    if any(value and key not in {
        "expressions", "from", "from_", "joins", "where", "group", "having", "order", "limit", "offset",
    } for key, value in query.args.items()):
        raise UnsafeSQL("SELECT 使用了未授权的子句")
    return query


def _bind_views(query: exp.Select) -> dict[str, str]:
    source = query.args.get("from") or query.args.get("from_")
    if source is None:
        raise UnsafeSQL("SELECT 必须查询受控视图")
    tables = [source.this]
    for join in query.args.get("joins", ()):
        if (
            join.args.get("method") or join.args.get("using")
            or join.side not in {"", "LEFT"} or join.kind not in {"", "INNER", "OUTER"}
            or join.args.get("on") is None
        ):
            raise UnsafeSQL("仅支持带 ON 条件的内连接与左连接")
        tables.append(join.this)
    if len(tables) > 4:
        raise UnsafeSQL("最多可连接四个受控视图")
    aliases = {}
    for table in tables:
        if (
            not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier)
            or table.catalog or table.db not in {"", "public"} or table.name not in VIEW_COLUMNS
            or (table.args.get("alias") and table.args["alias"].args.get("columns"))
            or table.alias_or_name in aliases
            or any(value and key not in {"this", "alias", "db", "catalog", "only"}
                   for key, value in table.args.items())
        ):
            raise UnsafeSQL("FROM 和 JOIN 仅允许两张受控视图，连接时须使用不同别名")
        aliases[table.alias_or_name] = table.name
        table.set("db", exp.to_identifier("public", quoted=True))
    return aliases


def _expand_stars(query: exp.Select, aliases: dict[str, str]) -> None:
    columns = []
    for projection in query.expressions:
        if projection.is_star:
            if isinstance(projection, exp.Column) and (projection.catalog or projection.db):
                raise UnsafeSQL("星号至多使用视图名或别名限定")
            names = (projection.table,) if isinstance(projection, exp.Column) and projection.table else tuple(aliases)
            if any(name not in aliases for name in names):
                raise UnsafeSQL("星号引用了未知的视图")
            columns.extend(exp.column(column, table=name, quoted=True)
                           for name in names for column in VIEW_COLUMNS[aliases[name]])
        else:
            columns.append(projection)
    query.set("expressions", columns)


def _validate_columns(query: exp.Select, aliases: dict[str, str]) -> None:
    projection_aliases = {column.alias for column in query.expressions if isinstance(column, exp.Alias)}
    if len(projection_aliases) != sum(isinstance(column, exp.Alias) for column in query.expressions):
        raise UnsafeSQL("SELECT 输出别名必须唯一")
    for column in query.find_all(exp.Column):
        if column.db or column.catalog:
            raise UnsafeSQL("列至多使用视图名或别名限定")
        if column.table:
            columns = VIEW_COLUMNS.get(aliases.get(column.table, ""), {})
            allowed = column.name in columns
        else:
            by_alias = column.parent is query.args.get("group") or (
                isinstance(column.parent, exp.Ordered) and column.parent.parent is query.args.get("order")
            )
            allowed = (by_alias and column.name in projection_aliases) or sum(
                column.name in VIEW_COLUMNS[view] for view in aliases.values()
            ) == 1
        if not allowed:
            raise UnsafeSQL("SQL 引用了未授权或不明确的列")


def plan_query(sql: str) -> QueryPlan:
    query = _parse_select(sql)
    aliases = _bind_views(query)
    _expand_stars(query, aliases)
    _validate_columns(query, aliases)

    limit = query.args.get("limit")
    query.limit(min(_literal_integer(limit.expression), MAX_ROWS) if limit else MAX_ROWS, copy=False)
    if (offset := query.args.get("offset")) is not None:
        _literal_integer(offset.expression)
    for key in ("group", "order"):
        if (clause := query.args.get(key)) is not None:
            for item in clause.expressions:
                value = item.this if isinstance(item, exp.Ordered) else item
                if (
                    isinstance(value, exp.Literal) and value.is_int
                    and not 1 <= _literal_integer(value) <= len(query.expressions)
                ):
                    raise UnsafeSQL("排序或分组序号超出 SELECT 输出范围")

    aggregated = any(query.args.get(key) is not None for key in ("group", "having")) or any(
        isinstance(node, exp.AggFunc) for node in query.walk()
    )
    extra = []
    metadata = ()
    if not aggregated:
        operation_aliases = [name for name, view in aliases.items() if view == OPERATIONS]
        sheet_aliases = [name for name, view in aliases.items() if view != OPERATIONS]
        primary_order = operation_aliases + sheet_aliases
        metadata = tuple(SOURCE_COLUMNS | ROW_COLUMNS)
        for column in metadata:
            candidates = operation_aliases if column in ROW_COLUMNS else primary_order
            if not candidates:
                extra.append(exp.Null())
            elif len(candidates) == 1:
                extra.append(exp.column(column, table=candidates[0], quoted=True))
            else:
                extra.append(exp.Case(ifs=[
                    exp.If(
                        this=exp.Not(this=exp.Is(
                            this=exp.column("file_id", table=name, quoted=True), expression=exp.Null(),
                        )),
                        true=exp.column(column, table=name, quoted=True),
                    )
                    for name in candidates
                ]))
    for name in aliases:
        lineage = exp.column("file_id", table=name, quoted=True)
        if aggregated:
            lineage = exp.ArrayAgg(this=exp.Distinct(expressions=[lineage]))
        extra.append(lineage)
    query.set("expressions", query.expressions + [
        exp.alias_(column, f"{INTERNAL_PREFIX}{index}", quoted=True) for index, column in enumerate(extra)
    ])
    try:
        return QueryPlan(query.sql(dialect="postgres", comments=False), metadata, len(aliases), aggregated)
    except (SqlglotError, RecursionError):
        raise UnsafeSQL("无法生成受控 SQL") from None
