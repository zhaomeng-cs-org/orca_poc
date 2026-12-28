"""Admin-svc router registry (mounted under /api/v1/admin)."""

from fastapi import APIRouter

from app.admin.api.v1 import auth, datasources, rbac

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(rbac.router)
api_router.include_router(datasources.router)

__all__ = ["api_router"]
