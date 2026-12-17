from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Text, cast, func, or_, select

from app.core.auth import AdminUser
from app.db.models import AuditLog, User
from app.db.session import Database


router = APIRouter(tags=["审计"])

IMPORTANT_ACTIONS = (
    "UPLOAD_FILE",
    "UPLOAD_VERSION",
    "RESTORE_VERSION",
    "RENAME_MOVE",
    "SOFT_DELETE",
    "RESTORE_FILE",
    "PERMANENT_DELETE",
    "FORCE_UNLOCK",
    "CREATE_STYLE",
    "CREATE_FOLDER",
    "RENAME_FOLDER",
    "DELETE_FOLDER",
    "USER_CREATED",
    "PERMISSIONS_CHANGED",
    "PASSWORD_RESET",
    "LOGIN_LOCKED",
)

AUTH_ACTIONS = (
    "LOGIN",
    "LOGIN_FAILED",
    "LOGIN_LOCKED",
    "LOGOUT",
    "PASSWORD_CHANGED",
    "PASSWORD_RESET",
)


class AuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None
    actor_username: str | None = None
    actor_real_name: str | None = None
    action: str
    resource_type: str | None
    resource_id: UUID | None
    detail: dict[str, Any]
    ip_address: str | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntry]
    page: int
    page_size: int
    total: int


@router.get("/audit-logs")
def list_audit_logs(
    session: Database,
    admin: AdminUser,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    action: Annotated[str | None, Query(min_length=1, max_length=64, pattern=r"^[A-Z_]+$")] = None,
    category: Annotated[Literal["ALL", "IMPORTANT", "AUTH"] | None, Query()] = None,
    user_id: Annotated[UUID | None, Query()] = None,
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
) -> AuditPage:
    conditions = []
    if action is not None:
        conditions.append(AuditLog.action == action)
    elif category == "IMPORTANT":
        conditions.append(AuditLog.action.in_(IMPORTANT_ACTIONS))
    elif category == "AUTH":
        conditions.append(AuditLog.action.in_(AUTH_ACTIONS))
    if user_id is not None:
        conditions.append(AuditLog.user_id == user_id)
    if days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        conditions.append(AuditLog.created_at >= cutoff)
    if q and q.strip():
        term = q.strip()
        conditions.append(
            or_(
                User.real_name.icontains(term, autoescape=True),
                User.username.icontains(term, autoescape=True),
                cast(AuditLog.detail, Text).icontains(term, autoescape=True),
            )
        )

    base_join = select(AuditLog.id).outerjoin(User, AuditLog.user_id == User.id)
    rows_query = select(AuditLog, User.username, User.real_name).outerjoin(User, AuditLog.user_id == User.id)
    if conditions:
        base_join = base_join.where(*conditions)
        rows_query = rows_query.where(*conditions)

    total = session.scalar(select(func.count()).select_from(base_join.subquery()))
    rows = session.execute(
        rows_query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [
        AuditEntry(
            id=entry.id,
            user_id=entry.user_id,
            actor_username=username,
            actor_real_name=real_name,
            action=entry.action,
            resource_type=entry.resource_type,
            resource_id=entry.resource_id,
            detail=entry.detail,
            ip_address=entry.ip_address,
            created_at=entry.created_at,
        )
        for entry, username, real_name in rows
    ]
    return AuditPage(items=items, page=page, page_size=page_size, total=total)
