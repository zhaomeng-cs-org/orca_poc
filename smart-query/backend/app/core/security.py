"""Password hashing and JWT access tokens (HS256)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from jwt.exceptions import ExpiredSignatureError
from jwt.exceptions import InvalidTokenError as JwtInvalidTokenError
from passlib.context import CryptContext
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.errors import ErrorCode, InvalidTokenError

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return pwd_context.verify(plain, hashed)
    except ValueError:
        return False


class TokenClaims(BaseModel):
    model_config = ConfigDict(extra="allow")

    sub: uuid.UUID
    tenant_id: uuid.UUID
    jti: str
    perm_fp: str
    iss: str
    iat: datetime
    exp: datetime


@dataclass(frozen=True, slots=True)
class IssuedToken:
    access_token: str
    expires_in: int
    jti: str
    expires_at: datetime


def create_access_token(
    *,
    settings: Settings,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    permission_fingerprint: str,
) -> IssuedToken:
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.access_token_ttl_minutes)
    jti = uuid.uuid4().hex
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
        "jti": jti,
        "perm_fp": permission_fingerprint,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(
        claims,
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return IssuedToken(
        access_token=token,
        expires_in=int((expires_at - now).total_seconds()),
        jti=jti,
        expires_at=expires_at,
    )


def decode_access_token(token: str, settings: Settings) -> TokenClaims:
    try:
        raw = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["sub", "tenant_id", "jti", "exp", "iat", "iss"]},
        )
    except ExpiredSignatureError as exc:
        raise InvalidTokenError("Access token expired", code=ErrorCode.TOKEN_EXPIRED) from exc
    except JwtInvalidTokenError as exc:
        raise InvalidTokenError("Invalid access token") from exc
    try:
        return TokenClaims.model_validate(raw)
    except ValueError as exc:
        raise InvalidTokenError("Malformed access token claims") from exc
