"""Admin-svc router registry (mounted under /api/v1/admin)."""

from fastapi import APIRouter

from app.admin.api.v1 import (
    agents,
    audit,
    auth,
    datasources,
    query_history,
    quota,
    rbac,
    release,
    semantic,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(rbac.router)
api_router.include_router(datasources.router)
api_router.include_router(semantic.router)
api_router.include_router(release.router)
api_router.include_router(quota.router)
api_router.include_router(audit.router)
api_router.include_router(query_history.router)
api_router.include_router(agents.router)

__all__ = ["api_router"]
