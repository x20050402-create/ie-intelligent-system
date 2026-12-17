from uuid import UUID

from sqlalchemy.orm import Session

from app.db.models import AuditLog


def write_audit(
    session: Session,
    action: str,
    *,
    actor_id: UUID | None = None,
    resource_type: str | None = None,
    resource_id: UUID | None = None,
    detail: dict | None = None,
    ip_address: str | None = None,
) -> None:
    session.add(
        AuditLog(
            action=action,
            user_id=actor_id,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail or {},
            ip_address=ip_address,
        )
    )
