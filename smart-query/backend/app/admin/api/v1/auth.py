"""Auth endpoints: login, refresh, current user and permission set."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import CurrentPrincipal
from app.models.rbac import Tenant
from app.schemas.auth import (
    LoginRequest,
    MeResponse,
    PermissionsResponse,
    RefreshRequest,
    TenantSummary,
    TokenResponse,
    UserSummary,
)
from app.schemas.common import ERROR_RESPONSES
from app.services.auth import (
    AuthTokens,
    authenticate,
    create_token_pair,
    rotate_tokens,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _token_response(tokens: AuthTokens) -> TokenResponse:
    return TokenResponse(
        access_token=tokens.access.token,
        refresh_token=tokens.refresh.token,
        token_type="bearer",
        expires_in=tokens.access.expires_in,
        user=UserSummary(
            id=tokens.user.id,
            # M0: username == login email (dedicated username column lands in M1).
            username=tokens.user.email,
            display_name=tokens.user.display_name,
        ),
        tenant=TenantSummary(id=tokens.user.tenant_id, code=tokens.tenant_code),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    responses=ERROR_RESPONSES,
    summary="Password login (HS256 JWT, access + refresh)",
)
async def login(
    payload: LoginRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    settings = request.app.state.settings
    user = await authenticate(
        session=session,
        settings=settings,
        email=payload.email,
        password=payload.password,
        tenant_code=payload.tenant_code,
    )
    tokens = await create_token_pair(
        session=session,
        settings=settings,
        cache=request.app.state.permission_cache,
        user=user,
    )
    return _token_response(tokens)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses=ERROR_RESPONSES,
    summary="Rotate a refresh token into a new access/refresh pair",
)
async def refresh(
    payload: RefreshRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Refresh tokens are single-use: the presented jti is revoked immediately."""
    settings = request.app.state.settings
    tokens = await rotate_tokens(
        session=session,
        settings=settings,
        cache=request.app.state.permission_cache,
        refresh_store=request.app.state.refresh_store,
        refresh_token=payload.refresh_token,
    )
    return _token_response(tokens)


@router.get("/me", response_model=MeResponse, responses=ERROR_RESPONSES, summary="Current user")
async def me(
    principal: CurrentPrincipal,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MeResponse:
    tenant = await session.get(Tenant, principal.tenant_id)
    return MeResponse(
        id=principal.user_id,
        username=principal.username,
        display_name=principal.display_name,
        tenant=TenantSummary(
            id=principal.tenant_id,
            code=tenant.code if tenant is not None else "",
        ),
        roles=sorted(principal.roles),
        is_superuser=principal.is_superuser,
    )


@router.get(
    "/me/permissions",
    response_model=PermissionsResponse,
    responses=ERROR_RESPONSES,
    summary="Current flat permission codes + display-only roles",
)
async def my_permissions(principal: CurrentPrincipal) -> PermissionsResponse:
    return PermissionsResponse(
        permissions=sorted(principal.permissions),
        roles=sorted(principal.roles),
        perm_fingerprint=principal.perm_fp,
    )
