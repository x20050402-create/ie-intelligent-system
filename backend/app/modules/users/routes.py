from uuid import UUID

from fastapi import APIRouter, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.auth import AdminUser, effective_permissions, permission_snapshot
from app.core.errors import ApiError
from app.db.models import PermissionChangeLog, User, UserPermissions
from app.db.session import Database
from app.modules.users.schemas import (
    PermissionsPatch,
    TemporaryPassword,
    UserCreate,
    UserCreated,
    UserView,
    UserWithPermissions,
)
from app.modules.users.service import create_account, reset_password


router = APIRouter(prefix="/users", tags=["账号"])


def get_member(session: Session, user_id: UUID) -> User:
    user = session.get(User, user_id, with_for_update=True, populate_existing=True)
    if user is None:
        raise ApiError(404, "USER_NOT_FOUND", "账号不存在")
    if user.is_admin:
        raise ApiError(403, "MEMBER_REQUIRED", "此操作仅适用于普通成员")
    return user


@router.get("")
def list_users(session: Database, admin: AdminUser) -> list[UserWithPermissions]:
    users = session.scalars(select(User).order_by(User.username))
    return [
        UserWithPermissions(
            **UserView.model_validate(user).model_dump(), permissions=effective_permissions(session, user),
        )
        for user in users
    ]


@router.post("", status_code=201)
def create_user(
    body: UserCreate, session: Database, admin: AdminUser, request: Request, response: Response,
) -> UserCreated:
    user, password = create_account(
        session, username=body.username, real_name=body.real_name, department_id=admin.department_id,
    )
    result = UserCreated(
        **UserView.model_validate(user).model_dump(),
        permissions=effective_permissions(session, user),
        temporary_password=password,
    )
    write_audit(
        session, "USER_CREATED", actor_id=admin.id, resource_type="user", resource_id=user.id,
        ip_address=request.client.host if request.client else None,
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.patch("/{user_id}/permissions")
def update_permissions(
    user_id: UUID, body: PermissionsPatch, session: Database, admin: AdminUser, request: Request,
) -> dict[str, bool]:
    user = get_member(session, user_id)
    permissions = session.get(UserPermissions, user.id)
    before = permission_snapshot(permissions)
    after = before | body.model_dump(exclude_unset=True)
    if before != after:
        if permissions is None:
            session.add(UserPermissions(user_id=user.id, **after))
        else:
            for key, value in after.items():
                setattr(permissions, key, value)
        session.add(
            PermissionChangeLog(
                operator_id=admin.id, target_user_id=user.id, before_permissions=before, after_permissions=after,
            )
        )
        write_audit(
            session, "PERMISSIONS_CHANGED", actor_id=admin.id, resource_type="user", resource_id=user.id,
            detail={"before_permissions": before, "after_permissions": after},
            ip_address=request.client.host if request.client else None,
        )
        session.commit()
    return after


@router.post("/{user_id}/reset-password")
def reset_member_password(
    user_id: UUID, session: Database, admin: AdminUser, request: Request, response: Response,
) -> TemporaryPassword:
    user = get_member(session, user_id)
    password = reset_password(
        session, user, actor_id=admin.id, source="api", ip_address=request.client.host if request.client else None,
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return TemporaryPassword(temporary_password=password)
