from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.errors import ApiError
from app.core.security import hash_password, temporary_password
from app.db.models import User, UserPermissions


def create_account(
    session: Session, *, username: str, real_name: str, is_admin: bool = False, department_id: str = "ie",
) -> tuple[User, str]:
    password = temporary_password()
    statement = (
        insert(User)
        .values(
            username=username, real_name=real_name, password_hash=hash_password(password),
            is_admin=is_admin, department_id=department_id,
        )
        .on_conflict_do_nothing(index_elements=[User.username])
        .returning(User)
    )
    user = session.scalar(statement)
    if user is None:
        raise ApiError(409, "USERNAME_EXISTS", "用户名已存在")
    session.add(UserPermissions(user_id=user.id))
    session.flush()
    return user, password


def reset_password(
    session: Session, user: User, *, actor_id: UUID | None, source: str, ip_address: str | None = None,
) -> str:
    """Reset the account in the caller's transaction, with its user row locked."""
    password = temporary_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.failed_login_attempts = 0
    user.locked_until = None
    user.token_version += 1
    write_audit(
        session, "PASSWORD_RESET", actor_id=actor_id, resource_type="user",
        resource_id=user.id, ip_address=ip_address, detail={"source": source},
    )
    return password


def disable_account(session: Session, user_id: UUID, *, actor_id: UUID) -> None:
    """Disable the account atomically with session invalidation in the caller's transaction."""
    user = session.get(User, user_id, with_for_update=True, populate_existing=True)
    if user is None:
        raise ApiError(404, "USER_NOT_FOUND", "账号不存在")
    if user.is_active:
        user.is_active = False
        user.token_version += 1
        write_audit(session, "ACCOUNT_DISABLED", actor_id=actor_id, resource_type="user", resource_id=user.id)
