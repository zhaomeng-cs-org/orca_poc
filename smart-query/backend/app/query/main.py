"""query-svc — data plane ASGI entry point.

Run:  uv run uvicorn app.query.main:app --port 8002

The data plane never seeds or mutates RBAC; it only validates tokens against the
shared permission cache/DB and reads published release snapshots (M1+).
"""

from __future__ import annotations

from app.core.app_factory import create_service_app
from app.core.config import get_settings
from app.query.api.v1 import api_router

_settings = get_settings()

app = create_service_app(
    settings=_settings,
    service_name="query-svc",
    router_prefix=_settings.query_router_prefix,
    routers=[api_router],
    seed_on_startup=False,
)
# Tests and the M2 to M3 transition may replace this before the first turn.
app.state.turn_generator = None

__all__ = ["app"]
