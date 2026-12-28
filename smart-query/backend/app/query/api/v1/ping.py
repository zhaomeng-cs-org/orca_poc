"""Data-plane M0 endpoints (placeholders only; business logic starts in M1)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.rbac import Principal, require_permission
from app.schemas.auth import PingResponse, WhoAmIResponse

router = APIRouter(tags=["query"])


@router.get("/ping", response_model=PingResponse, summary="Public liveness of query-svc")
async def ping() -> PingResponse:
    return PingResponse(service="query-svc")


@router.get(
    "/whoami",
    response_model=WhoAmIResponse,
    summary="Protected sample: RBAC also enforced on the data plane",
)
async def whoami(
    principal: Annotated[Principal, Depends(require_permission("dp:query:read"))],
) -> WhoAmIResponse:
    return WhoAmIResponse(
        service="query-svc",
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        email=principal.email,
        perm_fp=principal.perm_fp,
    )
