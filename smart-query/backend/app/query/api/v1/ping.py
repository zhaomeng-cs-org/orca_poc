"""Data-plane M0 endpoints (placeholders only; business logic starts in M1)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.rbac import Principal, require_permission
from app.schemas.auth import PingResponse, WhoAmIResponse
from app.schemas.common import ERROR_RESPONSES

router = APIRouter(tags=["query"])


@router.get("/ping", response_model=PingResponse, summary="Public liveness of query-svc")
async def ping() -> PingResponse:
    return PingResponse(service="query-svc")


@router.get(
    "/whoami",
    response_model=WhoAmIResponse,
    responses=ERROR_RESPONSES,
    summary="Protected sample: RBAC also enforced on the data plane",
)
async def whoami(
    principal: Annotated[Principal, Depends(require_permission("session:read:self"))],
) -> WhoAmIResponse:
    return WhoAmIResponse(
        service="query-svc",
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        username=principal.username,
        perm_fingerprint=principal.perm_fp,
    )
