"""Auth endpoints: login, current user, current permission set."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import CurrentPrincipal, build_principal_snapshot
from app.core.security import create_access_token
from app.schemas.auth import (
    LoginRequest,
    MeResponse,
    PermissionsResponse,
    TokenResponse,
    UserSummary,
)
from app.services.auth import authenticate, cache_principal_snapshot

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse, summary="Password login (HS256 JWT)")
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
    snapshot = await build_principal_snapshot(session, user)
    await cache_principal_snapshot(request.app.state.permission_cache, snapshot)
    issued = create_access_token(
        settings=settings,
        user_id=user.id,
        tenant_id=user.tenant_id,
        permission_fingerprint=snapshot.perm_fp,
    )
    return TokenResponse(
        access_token=issued.access_token,
        expires_in=issued.expires_in,
        perm_fp=snapshot.perm_fp,
        user=UserSummary.model_validate(user),
    )


@router.get("/me", response_model=MeResponse, summary="Current user")
async def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        id=principal.user_id,
        tenant_id=principal.tenant_id,
        email=principal.email,
        display_name=principal.display_name,
        is_superuser=principal.is_superuser,
        status=principal.status,
    )


@router.get(
    "/me/permissions",
    response_model=PermissionsResponse,
    summary="Current effective permission set + fingerprint",
)
async def my_permissions(principal: CurrentPrincipal) -> PermissionsResponse:
    return PermissionsResponse(
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        perm_fp=principal.perm_fp,
        is_superuser=principal.is_superuser,
        permissions=sorted(principal.permissions),
    )
