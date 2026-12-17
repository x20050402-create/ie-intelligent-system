from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.auth import PasswordTransitionUser, authenticate, check_account, effective_permissions
from app.core.errors import ApiError, unauthorized
from app.core.security import hash_password, issue_token, temporary_password, verify_password
from app.db.models import User
from app.db.session import Database
from app.modules.users.schemas import UserView, Username


router = APIRouter(prefix="/auth", tags=["认证"])
Password = Annotated[SecretStr, Field(min_length=1, max_length=1024)]


class LoginRequest(BaseModel):
    username: Username
    password: Password


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class ChangePasswordRequest(BaseModel):
    current_password: Password
    new_password: Password


class AccessResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LoginResponse(AccessResponse):
    refresh_token: str
    user: UserView
    permissions: dict[str, bool]
    must_change_password: bool


class MeResponse(BaseModel):
    user: UserView
    permissions: dict[str, bool]
    must_change_password: bool


@lru_cache(maxsize=1)
def dummy_password_hash() -> str:
    return hash_password(temporary_password())


def audit_auth_event(session: Session, action: str, request: Request, user: User | None) -> None:
    user_id = user.id if user is not None else None
    write_audit(
        session, action, actor_id=user_id, resource_type="user", resource_id=user_id,
        ip_address=request.client.host if request.client else None,
    )


@router.post("/login")
def login(body: LoginRequest, session: Database, request: Request, response: Response) -> LoginResponse:
    user = session.scalar(select(User).where(User.username == body.username).with_for_update())
    now = datetime.now(timezone.utc)
    if user is not None:
        check_account(user, now)
    password_hash = user.password_hash if user is not None else dummy_password_hash()
    password_matches = verify_password(body.password.get_secret_value(), password_hash)
    if user is None or not password_matches:
        locked = False
        if user is not None:
            if user.locked_until is not None:
                user.locked_until = None
                user.failed_login_attempts = 0
            user.failed_login_attempts += 1
            locked = user.failed_login_attempts >= 5
            if locked:
                user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=15)
                audit_auth_event(session, "LOGIN_LOCKED", request, user)
        audit_auth_event(session, "LOGIN_FAILED", request, user)
        session.commit()
        if locked:
            raise ApiError(403, "ACCOUNT_LOCKED", "账号已锁定，请稍后重试")
        raise ApiError(401, "INVALID_CREDENTIALS", "用户名或密码不正确")
    user.failed_login_attempts = 0
    user.locked_until = None
    result = LoginResponse(
        access_token=issue_token(user, "access"),
        refresh_token=issue_token(user, "refresh"),
        user=UserView.model_validate(user),
        permissions=effective_permissions(session, user),
        must_change_password=user.must_change_password,
    )
    audit_auth_event(session, "LOGIN", request, user)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/refresh")
def refresh(session: Database, response: Response, body: RefreshRequest | None = None) -> AccessResponse:
    if body is None or not body.refresh_token or len(body.refresh_token) > 4096:
        raise unauthorized()
    user = authenticate(session, body.refresh_token, "refresh", allow_password_change=True)
    response.headers["Cache-Control"] = "no-store"
    return AccessResponse(access_token=issue_token(user, "access"))


@router.post("/change-password", status_code=204)
def change_password(
    body: ChangePasswordRequest, session: Database, user: PasswordTransitionUser, request: Request,
) -> None:
    current_password = body.current_password.get_secret_value()
    new_password = body.new_password.get_secret_value()
    if not verify_password(current_password, user.password_hash):
        raise ApiError(400, "INCORRECT_PASSWORD", "当前密码不正确")
    if new_password == current_password:
        raise ApiError(400, "PASSWORD_UNCHANGED", "新密码必须与当前密码不同")
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.token_version += 1
    audit_auth_event(session, "PASSWORD_CHANGED", request, user)
    session.commit()


@router.get("/me")
def me(session: Database, user: PasswordTransitionUser, response: Response) -> MeResponse:
    response.headers["Cache-Control"] = "no-store"
    return MeResponse(
        user=UserView.model_validate(user),
        permissions=effective_permissions(session, user),
        must_change_password=user.must_change_password,
    )


@router.post("/logout", status_code=204)
def logout(session: Database, user: PasswordTransitionUser, request: Request) -> None:
    user.token_version += 1
    audit_auth_event(session, "LOGOUT", request, user)
    session.commit()
