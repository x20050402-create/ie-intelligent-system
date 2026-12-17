#!/usr/bin/env python3
"""Reset an administrator password from a trusted server terminal."""

import argparse
import sys
from pathlib import Path

from sqlalchemy import select


# The backend is a sibling source tree when this script is run from a checkout.
backend = Path(__file__).resolve().parents[2] / "backend"
if backend.is_dir():
    sys.path.insert(0, str(backend))

from app.db.models import User
from app.db.session import session_factory
from app.modules.users.service import reset_password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    args = parser.parse_args()

    with session_factory().begin() as session:
        admin = session.scalar(
            select(User).where(User.username == args.username, User.is_admin.is_(True)).with_for_update()
        )
        if admin is None:
            parser.exit(1, "管理员账号不存在。\n")
        password = reset_password(session, admin, actor_id=None, source="cli")

    print(f"临时密码（首次登录后须修改）：{password}")


if __name__ == "__main__":
    main()
