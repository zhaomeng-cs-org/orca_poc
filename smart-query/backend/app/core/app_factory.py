"""Shared ASGI app factory used by both services.

The two services are separate ASGI applications and separate uvicorn entry
points; they only share this core, the models and the database schema.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.bootstrap import seed_defaults
from app.core.config import Settings
from app.core.db import create_engine, create_session_factory, ping_database, pool_usage
from app.core.errors import install_exception_handlers
from app.core.logging import bind_request_id, clear_request_context, configure_logging, get_logger
from app.core.preload import preload_background_thread_imports
from app.core.redis import PermissionCache, RefreshTokenStore, create_redis, ping_redis
from app.export.activities import ExportDependencies
from app.export.gateway import TemporalGateway
from app.export.storage import build_storage
from app.mq.config import MqClientConfig
from app.mq.metrics import MQ_METRICS
from app.mq.producer import RocketMqProducer
from app.mq.publisher import DirectEventPublisher
from app.mq.runtime import ConsumerRuntime, start_consumer_watchdog
from app.outbox.metrics import outbox_health
from app.query.release_sync import ReleaseSyncService

logger = get_logger(__name__)


def _turn_capabilities(settings: Settings) -> dict[str, Any]:
    """Expose which turn roles can call a model, without leaking endpoints."""

    if settings.turn_generator == "agentscope":
        model_roles = ["sql"]
        deterministic_roles = ["intent", "plan", "format"]
    else:
        model_roles = []
        deterministic_roles = []
    return {
        "turn_generator": settings.turn_generator,
        "model_roles": model_roles,
        "deterministic_roles": deterministic_roles,
        "chart_llm_suggestion": bool(settings.turn_chart_llm_suggestion),
        "max_tool_calls": settings.turn_max_tool_calls,
    }


def build_health_router(service_name: str) -> APIRouter:
    router = APIRouter(tags=["ops"])

    @router.get("/healthz", summary="Liveness/readiness probe")
    async def healthz(request: Request) -> dict[str, Any]:
        settings: Settings = request.app.state.settings
        db_ok = await ping_database(
            request.app.state.engine, timeout_seconds=settings.db_health_timeout_seconds
        )
        redis_ok = await ping_redis(
            request.app.state.redis, timeout_seconds=settings.redis_socket_timeout_seconds
        )
        datasource_verification: dict[str, Any] = {
            "verified": 0,
            "unverified": 0,
            "available": db_ok,
        }
        if db_ok:
            try:
                from sqlalchemy import func, select

                from app.models.semantic import Datasource

                async with request.app.state.session_factory() as session:
                    rows = await session.execute(
                        select(Datasource.verification_status, func.count()).group_by(
                            Datasource.verification_status
                        )
                    )
                    for verification_status, count in rows:
                        datasource_verification[str(verification_status)] = int(count)
            except Exception:
                datasource_verification["available"] = False
        # Degraded (not fatal): the process is alive, the DB is the critical
        # dependency. Redis loss is tolerated per SMQ_RBAC_FINGERPRINT_MODE.
        runtime: ConsumerRuntime | None = getattr(request.app.state, "mq_runtime", None)
        mq_consumer = (
            runtime.watchdog.healthz_fragment()
            if runtime is not None
            else {"status": "disabled", "live": True}
        )
        outbox = await outbox_health(
            request.app.state.session_factory,
            alert_threshold=settings.outbox_alert_threshold,
        )
        release_sync: ReleaseSyncService | None = getattr(request.app.state, "release_sync", None)
        release_sync_fragment = (
            release_sync.healthz_fragment() if release_sync is not None else {"status": "disabled"}
        )
        return {
            "status": "ok" if db_ok else "degraded",
            "service": service_name,
            "version": request.app.version,
            "capabilities": _turn_capabilities(settings),
            "database_pool": pool_usage(request.app.state.engine, settings, service_name),
            "mq_consumer": mq_consumer,
            "mq_metrics": MQ_METRICS.snapshot(),
            "outbox": outbox,
            "release_sync": release_sync_fragment,
            "checks": {
                "database": "ok" if db_ok else "unavailable",
                "redis": "ok" if redis_ok else "unavailable",
                # Doris/PG datasources stay "unverified" until a real instance
                # passes the M3 smoke suite; mocks cannot promote them.
                "datasources": datasource_verification,
            },
        }

    return router


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Bind a request id, log the request and echo the header back."""

    def __init__(self, app: Any, *, header_name: str) -> None:
        super().__init__(app)
        self._header_name = header_name

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get(self._header_name)
        request_id = bind_request_id(incoming)
        import time

        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "request_failed",
                method=request.method,
                path=request.url.path,
            )
            clear_request_context()
            raise
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers[self._header_name] = request_id
        logger.info(
            "request_completed",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=elapsed_ms,
        )
        clear_request_context()
        return response


def create_service_app(
    *,
    settings: Settings,
    service_name: str,
    router_prefix: str,
    routers: Sequence[APIRouter],
    seed_on_startup: bool = False,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(level=settings.log_level, json_logs=settings.log_json)
        # Third-party modules first used by background threads are imported
        # here, on the startup thread, before any thread exists. Rule and
        # rationale: docs/adr/ADR-0007-background-thread-import-preload.md.
        preload_background_thread_imports()
        engine = create_engine(settings, service_name=service_name)
        session_factory = create_session_factory(engine)
        redis = create_redis(settings)
        app.state.settings = settings
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.redis = redis
        app.state.permission_cache = PermissionCache(redis, settings)
        app.state.refresh_store = RefreshTokenStore(redis, settings)
        # Only the data plane consumes events in M3; enable with
        # SMQ_MQ_CONSUMER_TOPIC (point it at SMQ_MQ_EVENT_TOPIC). The handler
        # applies cp.release.activated / cp.agent.activated / cp.semantic.changed to the in-memory
        # release cache; the watchdog exposes liveness via /healthz.
        release_sync: ReleaseSyncService | None = None
        mq_runtime: ConsumerRuntime | None = None
        business_producer: RocketMqProducer | None = None
        business_publisher: DirectEventPublisher | None = None
        if service_name == "query-svc":
            release_sync = ReleaseSyncService(session_factory)
            release_sync.start()
            mq_runtime = start_consumer_watchdog(settings, handler=release_sync.handle_event)
            if settings.mq_business_events_enabled:
                producer = RocketMqProducer(
                    MqClientConfig(
                        endpoints=settings.mq_endpoints,
                        namespace=settings.mq_namespace,
                        request_timeout_seconds=settings.mq_request_timeout_seconds,
                    ),
                    (settings.mq_event_topic,),
                )

                def _send(envelope: Any) -> str:
                    return producer.send_event(envelope, topic=settings.mq_event_topic)

                business_producer = producer
                business_publisher = DirectEventPublisher(_send)
        app.state.release_sync = release_sync
        app.state.mq_runtime = mq_runtime
        app.state.business_event_publisher = business_publisher
        # Export needs object storage; without a secret_ref the endpoints
        # answer 503 instead of failing at request time. Temporal connects
        # lazily on the first handoff, so query-svc never blocks on it at boot.
        export_deps: ExportDependencies | None = None
        if service_name == "query-svc" and settings.storage_secret_ref:
            try:
                export_deps = ExportDependencies(
                    settings=settings,
                    session_factory=session_factory,
                    storage=build_storage(settings),
                )
            except Exception:
                logger.exception("export_storage_not_configured")
        app.state.export_deps = export_deps
        temporal_gateway = TemporalGateway(settings) if service_name == "query-svc" else None
        app.state.temporal_gateway = temporal_gateway

        if seed_on_startup and settings.bootstrap_on_startup:
            try:
                async with session_factory() as session:
                    await seed_defaults(settings, session)
            except SQLAlchemyError:
                logger.exception("bootstrap_seed_skipped_database_unavailable")

        # Real-LLM turns (agentscope) route through the LiteLLM proxy. If the
        # generator is enabled but no proxy endpoint is configured, every model
        # call will fail at request time; fail loudly at startup instead. Other
        # generator modes are unaffected.
        if settings.turn_generator == "agentscope" and not settings.litellm_api_base:
            logger.warning(
                "llm_generator_misconfigured",
                service=service_name,
                detail=(
                    "SMQ_TURN_GENERATOR=agentscope requires a LiteLLM proxy endpoint: set "
                    "SMQ_LITELLM_API_BASE (and SMQ_LITELLM_API_KEY) to the deployed proxy "
                    "from deploy/litellm-config.yaml. Real LLM turns will fail until set."
                ),
            )
        logger.info("service_started", service=service_name, environment=settings.environment)
        try:
            yield
        finally:
            if mq_runtime is not None:
                mq_runtime.stop()
            if release_sync is not None:
                await release_sync.stop()
            if business_producer is not None:
                business_producer.shutdown()
            if temporal_gateway is not None:
                await temporal_gateway.close()
            await redis.aclose()
            await engine.dispose()
            logger.info("service_stopped", service=service_name)

    app = FastAPI(
        title=f"{settings.app_name} — {service_name}",
        version="0.1.0",
        description=(
            "Smart Query M0 skeleton. Control plane (`admin-svc`) and data plane "
            "(`query-svc`) are independent ASGI apps sharing app.core/models."
        ),
        lifespan=lifespan,
        docs_url=f"{router_prefix}/docs",
        openapi_url=f"{router_prefix}/openapi.json",
    )

    app.add_middleware(RequestContextMiddleware, header_name=settings.request_id_header)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    install_exception_handlers(app)
    app.include_router(build_health_router(service_name))
    for router in routers:
        app.include_router(router, prefix=router_prefix)

    @app.get("/", include_in_schema=False)
    async def root() -> JSONResponse:
        return JSONResponse(
            {
                "service": service_name,
                "api_prefix": router_prefix,
                "docs": f"{router_prefix}/docs",
            }
        )

    return app
