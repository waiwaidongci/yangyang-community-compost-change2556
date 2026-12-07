"""Password verification and short-lived, project-scoped JWTs."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.config import settings
from src.database import pool
from src.domain.contract import SLUG
from src.enums import Role
from src.errors import Problem
from src.models.users import by_id


def password_digest(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    key = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return f"{salt}:{key.hex()}"


def password_matches(password: str, expected: str | None) -> bool:
    salt = expected.split(":", 1)[0] if expected else "0" * 32
    actual = password_digest(password, salt)
    return hmac.compare_digest(actual, expected or "0" * len(actual))


def issue_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "iss": SLUG, "iat": now, "exp": now + timedelta(seconds=settings.token_seconds)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def read_token(token: str) -> str:
    return jwt.decode(
        token, settings.jwt_secret, issuer=SLUG, algorithms=["HS256"],
        options={"require": ["sub", "iss", "exp", "iat"]},
    )["sub"]


bearer = HTTPBearer(auto_error=False)


def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    if credentials is None:
        raise Problem(401, "unauthenticated", "Sign in to continue.")
    try:
        user_id = UUID(read_token(credentials.credentials))
    except (jwt.InvalidTokenError, ValueError):
        raise Problem(401, "invalid_token", "Token is invalid or expired.") from None
    with pool.connection() as conn:
        user = by_id(conn, user_id)
    if user is None:
        raise Problem(401, "account_inactive", "Account is unavailable.")
    return user


def require(role: Role):
    def check(user=Depends(current_user)):
        if user["role"] != role:
            raise Problem(403, "forbidden", f"Action requires role: {role}.")
        return user
    return check
