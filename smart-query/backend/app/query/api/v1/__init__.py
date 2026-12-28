"""Query-svc router registry (mounted under /api/v1/query)."""

from fastapi import APIRouter

from app.query.api.v1 import ping, sessions

api_router = APIRouter()
api_router.include_router(ping.router)
api_router.include_router(sessions.router)

__all__ = ["api_router"]
