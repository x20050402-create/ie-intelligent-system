"""Provision the first administrator from a trusted server terminal."""

import argparse

from pydantic import ValidationError
from sqlalchemy import select, text

from app.core.audit import write_audit
from app.core.errors import ApiError
from app.db.models import User
from app.db.session import session_factory
from app.modules.users.schemas import UserCreate
from app.modules.users.service import create_account


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    parser.add_argument("--real-name", required=True)
    args = parser.parse_args()

    try:
        account = UserCreate(username=args.username, real_name=args.real_name)
        with session_factory().begin() as session:
            session.execute(text("LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE"))
            if session.scalar(select(User.id).where(User.is_admin).limit(1)) is not None:
                parser.exit(1, "已有管理员账号。\n")
            user, password = create_account(session, **account.model_dump(), is_admin=True)
            write_audit(
                session, "USER_CREATED", resource_type="user", resource_id=user.id,
                detail={"source": "bootstrap"},
            )
    except ValidationError:
        parser.exit(1, "用户名或姓名格式无效。\n")
    except ApiError as exc:
        parser.exit(1, f"{exc.detail}\n")
    print(f"临时密码（首次登录后须修改）：{password}")


if __name__ == "__main__":
    main()
