from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.errors import ApiError, unauthorized
from app.core.security import TokenType, token_identity
from app.db.models import User, UserPermissions
from app.db.session import Database


bearer = HTTPBearer(auto_error=False)
BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
PERMISSION_KEYS = tuple(column.key for column in UserPermissions.__table__.columns if column.key != "user_id")


def check_account(user: User, now: datetime) -> None:
    if not user.is_active:
        raise ApiError(403, "ACCOUNT_DISABLED", "账号已禁用")
    if user.locked_until is not None and user.locked_until > now:
        raise ApiError(403, "ACCOUNT_LOCKED", "账号已锁定，请稍后重试")


def authenticate(
    session: Session,
    token: str,
    token_type: TokenType,
    *,
    allow_password_change: bool = False,
    lock_user: bool = False,
) -> User:
    user_id, version = token_identity(token, token_type)
    user = session.get(User, user_id, with_for_update=lock_user, populate_existing=True)
    if user is None or user.token_version != version:
        raise unauthorized()
    check_account(user, datetime.now(timezone.utc))
    if user.must_change_password and not allow_password_change:
        raise ApiError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改临时密码")
    return user


def current_user(session: Database, credentials: BearerCredentials) -> User:
    if credentials is None:
        raise unauthorized()
    return authenticate(session, credentials.credentials, "access")


def password_transition_user(session: Database, credentials: BearerCredentials) -> User:
    # Used only by change-password and logout. Recheck the token while holding the row lock.
    if credentials is None:
        raise unauthorized()
    return authenticate(
        session, credentials.credentials, "access", allow_password_change=True, lock_user=True,
    )


CurrentUser = Annotated[User, Depends(current_user)]
PasswordTransitionUser = Annotated[User, Depends(password_transition_user)]


def require_admin(user: CurrentUser) -> User:
    if not user.is_admin:
        raise ApiError(403, "ADMIN_REQUIRED", "仅管理员可执行此操作")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


def permission_snapshot(permissions: UserPermissions | None) -> dict[str, bool]:
    return {key: bool(getattr(permissions, key, False)) for key in PERMISSION_KEYS}


def effective_permissions(session: Session, user: User) -> dict[str, bool]:
    if user.is_admin:
        return dict.fromkeys(PERMISSION_KEYS, True)
    return permission_snapshot(session.get(UserPermissions, user.id))


def require_permissions(*keys: str, any_of: bool = False) -> Callable:
    if not keys or any(key not in PERMISSION_KEYS for key in keys):
        raise ValueError("Expected at least one valid permission key")

    def check(session: Database, user: CurrentUser) -> User:
        permissions = effective_permissions(session, user)
        evaluate = any if any_of else all
        if not evaluate(permissions[key] for key in keys):
            raise ApiError(403, "PERMISSION_DENIED", "未获得所需操作权限")
        return user

    return check
