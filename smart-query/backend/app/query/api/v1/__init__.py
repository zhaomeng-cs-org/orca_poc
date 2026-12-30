"""Query-svc router registry (mounted under /api/v1/query)."""

from fastapi import APIRouter

from app.export import api as export_api
from app.query.api.v1 import ping, sessions

api_router = APIRouter()
api_router.include_router(ping.router)
api_router.include_router(sessions.router)
api_router.include_router(export_api.router)

__all__ = ["api_router"]
