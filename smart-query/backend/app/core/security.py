"""Password hashing and JWT tokens (HS256, access + refresh)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from jwt.exceptions import ExpiredSignatureError
from jwt.exceptions import InvalidTokenError as JwtInvalidTokenError
from passlib.context import CryptContext
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.errors import (
    ErrorCode,
    InvalidRefreshTokenError,
    InvalidTokenError,
)

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

TokenType = Literal["access", "refresh"]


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
    token_type: TokenType
    perm_fp: str | None = None
    iss: str
    iat: datetime
    exp: datetime


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token: str
    expires_in: int
    jti: str
    expires_at: datetime
    token_type: TokenType


def _encode(
    *,
    settings: Settings,
    token_type: TokenType,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    ttl: timedelta,
    permission_fingerprint: str | None,
) -> IssuedToken:
    now = datetime.now(UTC)
    expires_at = now + ttl
    jti = uuid.uuid4().hex
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
        "jti": jti,
        "token_type": token_type,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    if permission_fingerprint is not None:
        claims["perm_fp"] = permission_fingerprint
    token = jwt.encode(
        claims,
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return IssuedToken(
        token=token,
        expires_in=int(ttl.total_seconds()),
        jti=jti,
        expires_at=expires_at,
        token_type=token_type,
    )


def create_access_token(
    *,
    settings: Settings,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    permission_fingerprint: str,
) -> IssuedToken:
    return _encode(
        settings=settings,
        token_type="access",
        user_id=user_id,
        tenant_id=tenant_id,
        ttl=timedelta(minutes=settings.access_token_ttl_minutes),
        permission_fingerprint=permission_fingerprint,
    )


def create_refresh_token(
    *,
    settings: Settings,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> IssuedToken:
    return _encode(
        settings=settings,
        token_type="refresh",
        user_id=user_id,
        tenant_id=tenant_id,
        ttl=timedelta(hours=settings.refresh_token_ttl_hours),
        permission_fingerprint=None,
    )


def decode_token(token: str, settings: Settings, *, expected_type: TokenType) -> TokenClaims:
    """Decode and verify a token, enforcing its ``token_type`` claim."""
    try:
        raw = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["sub", "tenant_id", "jti", "exp", "iat", "iss"]},
        )
    except ExpiredSignatureError as exc:
        if expected_type == "refresh":
            raise InvalidRefreshTokenError(
                "Refresh token expired", code=ErrorCode.TOKEN_EXPIRED
            ) from exc
        raise InvalidTokenError("Access token expired", code=ErrorCode.TOKEN_EXPIRED) from exc
    except JwtInvalidTokenError as exc:
        if expected_type == "refresh":
            raise InvalidRefreshTokenError("Invalid refresh token") from exc
        raise InvalidTokenError("Invalid access token") from exc

    try:
        claims = TokenClaims.model_validate(raw)
    except ValueError as exc:
        if expected_type == "refresh":
            raise InvalidRefreshTokenError("Malformed refresh token claims") from exc
        raise InvalidTokenError("Malformed access token claims") from exc

    if claims.token_type != expected_type:
        if expected_type == "refresh":
            raise InvalidRefreshTokenError("Token is not a refresh token")
        raise InvalidTokenError("Token is not an access token")
    return claims
