from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import jwt_secret
from app.core.errors import unauthorized
from app.db.models import User


TokenType = Literal["access", "refresh"]
TOKEN_TTL = {"access": timedelta(minutes=15), "refresh": timedelta(days=7)}
password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def temporary_password() -> str:
    return token_urlsafe(24)


def issue_token(user: User, token_type: TokenType) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user.id),
            "token_version": user.token_version,
            "type": token_type,
            "iat": now,
            "exp": now + TOKEN_TTL[token_type],
            "jti": str(uuid4()),
        },
        jwt_secret(),
        algorithm="HS256",
    )


def token_identity(token: str, token_type: TokenType) -> tuple[UUID, int]:
    try:
        claims = jwt.decode(
            token,
            jwt_secret(),
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "sub", "type", "token_version"]},
        )
        version = claims["token_version"]
        if claims["type"] != token_type or type(version) is not int or version < 1:
            raise ValueError("Invalid token claims")
        return UUID(claims["sub"]), version
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise unauthorized() from None
