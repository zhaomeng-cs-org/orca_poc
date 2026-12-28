"""Admin-svc router registry (mounted under /api/v1/admin)."""

from fastapi import APIRouter

from app.admin.api.v1 import auth, datasources, rbac, semantic

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(rbac.router)
api_router.include_router(datasources.router)
api_router.include_router(semantic.router)

__all__ = ["api_router"]
