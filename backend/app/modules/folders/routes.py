from collections import deque
import re
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.auth import require_permissions
from app.core.config import file_storage_dir
from app.core.errors import ApiError
from app.db.models import File, Folder, User
from app.db.session import Database
from app.modules.files.service import purge_file
from app.modules.files.storage import backup_protection


router = APIRouter(prefix="/folders", tags=["folders"])
ViewFolders = Annotated[User, Depends(require_permissions("can_view_file"))]
CreateFolders = Annotated[User, Depends(require_permissions("can_create_folder"))]
RenameFolders = Annotated[User, Depends(require_permissions("can_rename_move"))]
DeleteFolders = Annotated[User, Depends(require_permissions("can_delete_file"))]
ROOT_NAME = "IE共享资料"
STYLE_CHILDREN = ("工序表", "工艺单", "其他资料")


def _clean_name(raw: str, max_len: int, code: str, message: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    if (
        not cleaned
        or len(cleaned) > max_len
        or cleaned in {".", ".."}
        or any(char in cleaned for char in ("/", "\\", "\0"))
        or any(ord(char) < 32 for char in cleaned)
    ):
        raise ApiError(400, code, message)
    return cleaned


def _subtree_ids(session: Session, root_id: UUID) -> list[UUID]:
    all_rows = session.execute(select(Folder.id, Folder.parent_id)).all()
    children_map: dict[UUID | None, list[UUID]] = {}
    for fid, pid in all_rows:
        children_map.setdefault(pid, []).append(fid)
    ordered: list[UUID] = []
    queue = deque([root_id])
    while queue:
        current = queue.popleft()
        ordered.append(current)
        queue.extend(children_map.get(current, []))
    return ordered


class FolderData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    name: str
    folder_type: str
    style_code: str | None


class FolderNode(FolderData):
    children: list["FolderNode"] = Field(default_factory=list)


class NewStyle(BaseModel):
    style_code: str = Field(min_length=1, max_length=64)


class NewFolder(BaseModel):
    parent_id: UUID
    name: str = Field(min_length=1, max_length=128)


class RenameFolder(BaseModel):
    name: str = Field(min_length=1, max_length=128)


def get_folder(session: Session, folder_id: UUID) -> Folder:
    folder = session.get(Folder, folder_id)
    if folder is None:
        raise ApiError(404, "FOLDER_NOT_FOUND", "目录不存在")
    return folder


def ensure_root(session: Session) -> Folder:
    query = select(Folder).where(Folder.parent_id.is_(None), Folder.folder_type == "ROOT", Folder.name == ROOT_NAME)
    root = session.scalar(query)
    if root is not None:
        return root
    # PostgreSQL's UNIQUE(parent_id, name) allows duplicate NULL parents.
    session.execute(text("SELECT pg_advisory_xact_lock(626006, 1)"))
    root = session.scalar(query)
    if root is None:
        root = Folder(name=ROOT_NAME, folder_type="ROOT")
        session.add(root)
        session.flush()
        general = Folder(parent_id=root.id, name="通用IE资料", folder_type="GENERAL")
        session.add(general)
        session.flush()
        session.add_all(
            Folder(parent_id=general.id, name=name, folder_type="SUBFOLDER")
            for name in ("SOP", "IE标准", "培训资料")
        )
    return root


def commit_folder(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if getattr(exc.orig.diag, "constraint_name", None) == "uq_folders_parent_name":
            raise ApiError(409, "FOLDER_NAME_CONFLICT", "同级目录已存在同名文件夹") from exc
        raise


@router.get("/tree")
def folder_tree(session: Database, user: ViewFolders) -> FolderNode:
    root = ensure_root(session)
    folders = session.scalars(select(Folder).order_by(Folder.name, Folder.id)).all()
    nodes = {folder.id: FolderNode.model_validate(folder) for folder in folders}
    for node in nodes.values():
        if node.parent_id in nodes:
            nodes[node.parent_id].children.append(node)
    session.commit()
    return nodes[root.id]


@router.post("/styles", status_code=201)
def create_style(data: NewStyle, session: Database, user: CreateFolders, request: Request) -> FolderNode:
    style_code = _clean_name(
        data.style_code, 64, "INVALID_STYLE_CODE",
        "款号名称无效（不能包含 /、\\ 等非法路径字符，示例：SS27 DEMO-01、BRAND-A S5 001）",
    ).upper()
    root = ensure_root(session)
    style = Folder(
        parent_id=root.id, name=style_code, folder_type="STYLE_ROOT",
        style_code=style_code, created_by=user.id,
    )
    # Assign an ID before flushing so constraint failures are handled at commit.
    style.id = uuid4()
    children = [
        Folder(parent_id=style.id, name=name, folder_type="SUBFOLDER", style_code=style_code, created_by=user.id)
        for name in STYLE_CHILDREN
    ]
    session.add_all([style, *children])
    write_audit(session, "CREATE_STYLE", actor_id=user.id, resource_type="folder", resource_id=style.id,
                detail={"style_code": style_code}, ip_address=request.client.host if request.client else None)
    commit_folder(session)
    node = FolderNode.model_validate(style)
    node.children = [FolderNode.model_validate(folder) for folder in children]
    return node


@router.post("", status_code=201)
def create_folder(data: NewFolder, session: Database, user: CreateFolders, request: Request) -> FolderData:
    name = _clean_name(data.name, 128, "INVALID_FOLDER_NAME", "文件夹名称无效")
    parent = get_folder(session, data.parent_id)
    if parent.folder_type not in {"GENERAL", "SUBFOLDER", "STYLE_ROOT"}:
        raise ApiError(400, "INVALID_PARENT_FOLDER", "请选择通用目录或款号目录")
    folder = Folder(
        id=uuid4(), parent_id=parent.id, name=name, folder_type="SUBFOLDER",
        style_code=parent.style_code, created_by=user.id,
    )
    session.add(folder)
    write_audit(session, "CREATE_FOLDER", actor_id=user.id, resource_type="folder", resource_id=folder.id,
                detail={"name": name, "parent_id": str(parent.id)}, ip_address=request.client.host if request.client else None)
    commit_folder(session)
    return FolderData.model_validate(folder)


@router.patch("/{folder_id}")
def rename_folder(
    folder_id: UUID, data: RenameFolder, session: Database, user: RenameFolders, request: Request,
) -> FolderData:
    folder = get_folder(session, folder_id)
    if folder.folder_type in {"ROOT", "GENERAL"}:
        raise ApiError(400, "PROTECTED_FOLDER", "系统内置根目录不允许重命名")
    max_len = 64 if folder.folder_type == "STYLE_ROOT" else 128
    new_name = _clean_name(data.name, max_len, "INVALID_FOLDER_NAME", "目录名称无效")
    if folder.folder_type == "STYLE_ROOT":
        new_name = new_name.upper()
    old_name = folder.name
    folder.name = new_name
    if folder.folder_type == "STYLE_ROOT":
        subtree = _subtree_ids(session, folder.id)
        for node in session.scalars(select(Folder).where(Folder.id.in_(subtree))):
            node.style_code = new_name
    write_audit(
        session, "RENAME_FOLDER", actor_id=user.id, resource_type="folder", resource_id=folder.id,
        detail={"old_name": old_name, "new_name": new_name, "folder_type": folder.folder_type},
        ip_address=request.client.host if request.client else None,
    )
    commit_folder(session)
    return FolderData.model_validate(folder)


@router.delete("/{folder_id}", status_code=204)
def delete_folder(folder_id: UUID, session: Database, user: DeleteFolders, request: Request) -> None:
    folder = get_folder(session, folder_id)
    if folder.folder_type in {"ROOT", "GENERAL"}:
        raise ApiError(400, "PROTECTED_FOLDER", "系统内置根目录不允许删除")
    folder_name = folder.name
    folder_type = folder.folder_type
    subtree = _subtree_ids(session, folder.id)
    files_in_subtree = session.scalars(select(File).where(File.folder_id.in_(subtree)).order_by(File.id)).all()
    if any(not item.is_deleted and item.lock_user_id is not None for item in files_in_subtree):
        raise ApiError(423, "FILE_LOCKED", "该目录下存在已检出锁定的文件，请先取消检出或由管理员强制解锁后再删除")

    ip = request.client.host if request.client else None
    deleted_filenames = [item.filename for item in files_in_subtree]
    if files_in_subtree:
        root = file_storage_dir()
        protection = backup_protection(session, root)
        for item in files_in_subtree:
            if protection.protects(item.id, root / str(item.id)):
                raise ApiError(409, "BACKUP_IN_PROGRESS", "目录下有文件正在受备份保护，请稍后重试")
        file_ids = [item.id for item in files_in_subtree]
        session.rollback()
        for fid in file_ids:
            target = session.get(File, fid)
            if target is not None:
                purge_file(session, target, actor=user, ip=ip)

    subtree = _subtree_ids(session, folder_id)
    for target_id in reversed(subtree):
        session.execute(delete(Folder).where(Folder.id == target_id))
    write_audit(
        session, "DELETE_FOLDER", actor_id=user.id, resource_type="folder", resource_id=folder_id,
        detail={
            "name": folder_name,
            "folder_type": folder_type,
            "deleted_files_count": len(deleted_filenames),
            "deleted_files": deleted_filenames[:20],
        },
        ip_address=ip,
    )
    session.commit()
