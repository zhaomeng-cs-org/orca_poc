"""admin-svc — control plane ASGI entry point.

Run:  uv run uvicorn app.admin.main:app --port 8001
"""

from __future__ import annotations

from app.admin.api.v1 import api_router
from app.core.app_factory import create_service_app
from app.core.config import get_settings

_settings = get_settings()

app = create_service_app(
    settings=_settings,
    service_name="admin-svc",
    router_prefix=_settings.admin_router_prefix,
    routers=[api_router],
    seed_on_startup=True,
)

__all__ = ["app"]
