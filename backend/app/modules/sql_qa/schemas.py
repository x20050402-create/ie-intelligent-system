from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel


SHEETS = "v_active_style_sheets"
OPERATIONS = "v_active_style_operations"

SOURCE_COLUMNS = {
    "file_id": "文件 UUID",
    "version_id": "有效解析版本 UUID",
    "style_folder_code": "款号目录编码",
    "filename": "文件名",
    "version_num": "有效解析版本号",
}
ROW_COLUMNS = {"row_index": "Excel 行号", "op_no": "工序号"}
VIEW_COLUMNS = {
    SHEETS: {
        "style_sheet_id": "工序表 UUID",
        **{key: SOURCE_COLUMNS[key] for key in ("file_id", "version_id", "filename", "version_num", "style_folder_code")},
        "customer_style_code": "客户款号", "customer_name": "客户",
        "style_desc": "款式", "prod_group": "生产组别", "merchandiser": "业务员",
        "workshop_gtm": "车间 GTM", "total_gtm": "总 GTM", "sheet_name": "工作表名",
        "updated_at": "同步时间",
    },
    OPERATIONS: {
        "style_sheet_id": "工序表 UUID",
        **SOURCE_COLUMNS,
        **ROW_COLUMNS,
        "part_name": "部位", "work_type": "工种", "op_name": "工序名称",
        "val_f": "F 列输入数值", "val_g": "G 列输入数值", "machine": "设备", "level": "级别",
        "std_time": "标准工时", "sec_time": "工时（秒）", "score": "积分",
        "limit_qty": "限生产数", "cancel_qty": "取消已生产数", "machine_category": "设备分类",
        "adj_1": "调整-1", "adj_2": "调整-2", "adj_3": "调整-3", "adj_4": "调整-4",
    },
}


class SQLSource(BaseModel):
    file_id: UUID
    version_id: UUID
    style_folder_code: str
    filename: str
    version_num: int


@dataclass(frozen=True)
class SQLResult:
    sql_executed: str
    sql_rows: list[dict[str, Any]]
    sql_sources: list[SQLSource]
