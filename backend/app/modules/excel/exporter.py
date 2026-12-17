from __future__ import annotations

from datetime import timedelta, timezone
from io import BytesIO
from pathlib import PurePosixPath
from posixpath import normpath
from shutil import copyfileobj
from typing import TYPE_CHECKING, BinaryIO
from uuid import UUID
from xml.dom.minidom import Element, parseString
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook

from app.modules.excel.diff import FIELD_COLUMNS
from app.modules.excel.parser import check_package, workbook_errors
if TYPE_CHECKING:
    from app.modules.excel.tracking import VersionDiff


SHEET_NAME = "系统修改记录"
HEADERS = (
    "版本号", "修改时间", "修改人", "工作表", "单元格位置", "工序号",
    "工序名称", "修改字段", "修改类型", "修改前", "修改后", "修改原因",
)
FIELD_LABELS = dict(zip(
    FIELD_COLUMNS,
    ("工序号", "部位", "工种", "工序名称", "F列数值", "G列数值", "设备", "级别", "标准工时", "工时（秒）",
     "积分", "限生产数", "取消已生产数", "设备分类", "调整-1", "调整-2", "调整-3", "调整-4"),
    strict=True,
))
CHANGE_TYPE_LABELS = {
    "ADD": "新增",
    "MODIFY": "修改",
    "DELETE": "删除",
    "SUSPECT_OP_NO_CHANGE": "疑似改号",
    "MANUAL_CHECK": "人工核对",
}
BEIJING_TZ = timezone(timedelta(hours=8))
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _changelog_xml(diff: VersionDiff, version_num: int, names: dict[UUID, str], uploader_id: UUID) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = SHEET_NAME
    sheet.append(HEADERS)
    for row_index, item in enumerate(diff.items, 2):
        column = FIELD_COLUMNS.get(item.field_name)
        timestamp = item.updated_at or diff.batch.created_at
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        time_text = timestamp.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
        values = (
            f"V{version_num}", time_text, names.get(item.updated_by or uploader_id),
            diff.batch.sheet_name, f"{column or 'A'}{item.row_index}", item.op_no, item.op_name,
            FIELD_LABELS.get(item.field_name, "整行工序"),
            CHANGE_TYPE_LABELS.get(item.change_type, item.change_type),
            item.old_value, item.new_value, item.reason,
        )
        # Formula and error strings in a changelog are literal text.
        for column_index, value in enumerate(values, 1):
            if value is not None:
                sheet.cell(row_index, column_index, value).data_type = "s"
    buffer = BytesIO()
    book.save(buffer)
    with ZipFile(buffer) as archive:
        return archive.read("xl/worksheets/sheet1.xml")


def _elements(node, namespace: str, local_name: str) -> list[Element]:
    return list(node.getElementsByTagNameNS(namespace, local_name))


def _append(parent: Element, namespace: str, local_name: str, **attributes: str) -> Element:
    prefix = parent.prefix
    node = parent.ownerDocument.createElementNS(namespace, f"{prefix}:{local_name}" if prefix else local_name)
    for key, value in attributes.items():
        node.setAttribute(key, value)
    parent.appendChild(node)
    return node


def _target(parent: str, relation: Element) -> str:
    value = relation.getAttribute("Target")
    if not value or relation.getAttribute("TargetMode") == "External":
        raise ValueError("Expected an internal workbook relationship")
    path = normpath(value.lstrip("/") if value.startswith("/") else str(PurePosixPath(parent) / value))
    if path in {"", ".", ".."} or path.startswith("../"):
        raise ValueError("Invalid workbook relationship")
    return path


def _keep_visible(workbook, sheets: list[Element], hidden_index: int) -> None:
    visible = [index for index, sheet in enumerate(sheets)
               if index != hidden_index and sheet.getAttribute("state") in {"", "visible"}]
    if not visible:
        raise ValueError("The workbook must retain a visible sheet")
    for view in _elements(workbook, MAIN_NS, "workbookView"):
        for attribute in ("activeTab", "firstSheet"):
            if int(view.getAttribute(attribute) or 0) == hidden_index:
                view.setAttribute(attribute, str(visible[0]))


def _remove_replaced_sheet_from_chain(archive: ZipFile, rels, book_dir: str, sheet_id: str) -> dict[str, bytes | None]:
    chain_type = f"{REL_NS}/calcChain"
    relation = next((rel for rel in _elements(rels, PKG_REL_NS, "Relationship")
                     if rel.getAttribute("Type") == chain_type), None)
    if relation is None:
        return {}
    name = _target(book_dir, relation)
    chain = parseString(archive.read(name))
    entries = _elements(chain, MAIN_NS, "c")
    current_sheet = None
    removed = 0
    for entry in entries:
        current_sheet = entry.getAttribute("i") or current_sheet
        if current_sheet == sheet_id:
            entry.parentNode.removeChild(entry)
            removed += 1
    if not removed:
        return {}
    if removed < len(entries):
        return {name: chain.toxml(encoding="utf-8")}

    # calcChain is optional, but the part and its indexes must agree.
    relation.parentNode.removeChild(relation)
    types_name = "[Content_Types].xml"
    types = parseString(archive.read(types_name))
    for element in _elements(types, CONTENT_NS, "Override"):
        if element.getAttribute("PartName") == f"/{name}":
            element.parentNode.removeChild(element)
    return {name: None, types_name: types.toxml(encoding="utf-8")}



def export_changelog(source: BinaryIO, diff: VersionDiff, version_num: int, names: dict[UUID, str], uploader_id: UUID) -> bytes:
    """Change only the changelog sheet and the OPC members that locate it."""
    with workbook_errors():
        check_package(source)
    with ZipFile(source) as archive:
        package_rels = parseString(archive.read("_rels/.rels"))
        book_relation = next(
            rel for rel in _elements(package_rels, PKG_REL_NS, "Relationship")
            if rel.getAttribute("Type") == f"{REL_NS}/officeDocument"
        )
        book_path = _target("", book_relation)
        book_file = PurePosixPath(book_path)
        rels_path = str(book_file.parent / "_rels" / f"{book_file.name}.rels")
        workbook = parseString(archive.read(book_path))
        rels = parseString(archive.read(rels_path))
        container, = _elements(workbook, MAIN_NS, "sheets")
        sheets = _elements(container, MAIN_NS, "sheet")
        by_id = {rel.getAttribute("Id"): rel for rel in _elements(rels, PKG_REL_NS, "Relationship")}
        existing = next((sheet for sheet in sheets if sheet.getAttribute("name") == SHEET_NAME), None)
        replacements = {}
        if existing is not None:
            rel = by_id[existing.getAttributeNS(REL_NS, "id")]
            if rel.getAttribute("Type") != f"{REL_NS}/worksheet":
                raise ValueError("The changelog name is occupied by a non-worksheet")
            sheet_path = _target(str(book_file.parent), rel)
            if sheet_path not in archive.namelist():
                raise ValueError("The changelog worksheet is missing")
            _keep_visible(workbook, sheets, sheets.index(existing))
            existing.setAttribute("state", "hidden")
            replacements.update(_remove_replaced_sheet_from_chain(
                archive, rels, str(book_file.parent), existing.getAttribute("sheetId"),
            ))
            if None in replacements.values():
                replacements[rels_path] = rels.toxml(encoding="utf-8")
        else:
            existing_ids = [int(sheet.getAttribute("sheetId")) for sheet in sheets]
            sheet_id = max(existing_ids, default=0) + 1
            counter = sheet_id
            names_in_package = set(archive.namelist())
            while True:
                sheet_path = str(book_file.parent / "worksheets" / f"ieChangelog{counter}.xml")
                if sheet_path not in names_in_package and f"rIdIEChangelog{counter}" not in by_id:
                    break
                counter += 1
            rel_id = f"rIdIEChangelog{counter}"
            sheet = _append(container, MAIN_NS, "sheet", name=SHEET_NAME, sheetId=str(sheet_id), state="hidden")
            sheet.setAttribute("xmlns:r", REL_NS)
            sheet.setAttributeNS(REL_NS, "r:id", rel_id)
            _append(rels.documentElement, PKG_REL_NS, "Relationship", Id=rel_id,
                    Type=f"{REL_NS}/worksheet", Target=f"/{sheet_path}")
            types_path = "[Content_Types].xml"
            types = parseString(archive.read(types_path))
            _append(types.documentElement, CONTENT_NS, "Override", PartName=f"/{sheet_path}",
                    ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
            replacements[rels_path] = rels.toxml(encoding="utf-8")
            replacements[types_path] = types.toxml(encoding="utf-8")

        replacements[book_path] = workbook.toxml(encoding="utf-8")
        replacements[sheet_path] = _changelog_xml(diff, version_num, names, uploader_id)
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as exported:
            exported.comment = archive.comment
            for info in archive.infolist():
                if info.filename in replacements:
                    data = replacements.pop(info.filename)
                    if data is not None:
                        exported.writestr(info, data)
                else:
                    with archive.open(info) as src_part, exported.open(info, "w") as dest_part:
                        copyfileobj(src_part, dest_part)
            for name, data in replacements.items():
                exported.writestr(name, data)
        return output.getvalue()
