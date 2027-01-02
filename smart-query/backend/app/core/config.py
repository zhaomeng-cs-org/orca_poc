"""Application settings loaded from environment variables (``SMQ_`` prefix)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["local", "test", "staging", "production"]
FingerprintMode = Literal["degrade", "strict"]


class Settings(BaseSettings):
    """Central configuration.

    Every value can be overridden with ``SMQ_<UPPER_SNAKE_CASE>`` env vars,
    e.g. ``SMQ_DATABASE_URL``. Ports match ``deploy/docker-compose.yml`` and
    ``.env.example`` (PostgreSQL 5433, Redis 6380 on the host, to coexist with
    other local stacks).
    """

    model_config = SettingsConfigDict(
        env_prefix="SMQ_",
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # -- runtime ---------------------------------------------------------
    app_name: str = "smart-query"
    environment: Environment = "local"
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool = True
    request_id_header: str = "X-Request-ID"

    # -- database --------------------------------------------------------
    database_url: str = "postgresql+asyncpg://smq:smq@localhost:5433/smq"
    database_echo: bool = False
    # Per-service pools: each ASGI process owns one engine. Sizes are derived
    # from the concurrency targets in README "容量与连接池" (query-svc: 100
    # concurrent turns; admin-svc: 4 gated imports + admin CRUD).
    admin_db_pool_size: int = 10
    admin_db_max_overflow: int = 5
    query_db_pool_size: int = 25
    query_db_max_overflow: int = 10
    db_pool_timeout_seconds: float = 5.0
    db_health_timeout_seconds: float = 1.5

    # -- redis -----------------------------------------------------------
    redis_url: str = "redis://localhost:6380/0"
    redis_socket_timeout_seconds: float = 1.0
    redis_perm_ttl_seconds: int = 300
    redis_key_prefix: str = "smq"
    # What a protected endpoint does when Redis is unreachable:
    #   degrade -> validate permissions straight from PostgreSQL (safe, slower)
    #   strict  -> fail closed with 503 SERVICE_UNAVAILABLE
    rbac_fingerprint_mode: FingerprintMode = "degrade"

    # -- auth ------------------------------------------------------------
    jwt_secret: SecretStr = SecretStr("dev-only-secret-change-me-0123456789abcdef")
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_issuer: str = "smq-admin"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_hours: int = 8
    password_min_length: int = 8

    # -- semantic import concurrency -------------------------------------
    # Imports are heavy (parse + one transaction); bound how many run at once
    # across all replicas. The per-model lock is always exclusive.
    import_max_concurrency: int = 4
    import_lock_ttl_seconds: int = 300

    # -- datasource adapters ---------------------------------------------
    datasource_pool_min_size: int = 0
    datasource_pool_max_size: int = 5
    datasource_connect_timeout_seconds: float = 5.0
    datasource_command_timeout_seconds: float = 10.0
    datasource_statement_timeout_ms: int = 5000
    datasource_probe_timeout_seconds: float = 5.0
    datasource_row_limit_default: int = 200
    datasource_row_limit_max: int = 5000
    # Whole verify-suite budget: a hung/malicious endpoint must not let the
    # verify call linger past this wall-clock limit (F6).
    datasource_verify_timeout_seconds: float = 30.0

    # -- data plane turns / SSE ------------------------------------------
    turn_generator: Literal["agentscope", "mock"] = "agentscope"
    turn_mock_script: Literal["normal", "error", "clarify", "timeout"] = "normal"
    # Whole-turn orchestration budget (all roles, including SQL retries).
    turn_llm_max_calls: int = 3
    turn_llm_timeout_seconds: float = 25.0
    # Only the table rule asks the format role for a chart suggestion; the
    # deterministic rule still validates every suggestion.
    turn_chart_llm_suggestion: bool = True
    # Hard ceiling enforced by the toolkit wrapper, independent of how many
    # tools the model chooses to call.
    turn_max_tool_calls: int = 20
    # LiteLLM proxy/route credentials. Model names are role aliases resolved by
    # deploy/litellm-config.yaml; app code never names a concrete model id.
    litellm_api_base: str | None = None
    litellm_api_key: SecretStr | None = None
    sse_heartbeat_seconds: float = 15.0
    sse_turn_timeout_seconds: float = 300.0
    # After a terminal event the transport peeks for one extra item so a
    # generator that writes past its terminal fails loudly; 0 disables it.
    sse_terminal_audit_seconds: float = 0.05

    # -- event bus (M3) ---------------------------------------------------
    # MQ stays off unless a deployment explicitly enables a consumer: the
    # M3 block ships the transport, outbox and watchdog, not business handlers.
    mq_endpoints: str = "127.0.0.1:8081"
    mq_namespace: str = ""
    mq_request_timeout_seconds: int = 3
    mq_event_topic: str = "smq-events"
    mq_consumer_group: str = "smq-event-consumer"
    mq_consumer_topic: str = ""
    # Backlog = broker offset - consumer offset, read via the broker admin CLI
    # (the gRPC SDK has no offset API). Empty disables the idle-stall path.
    mq_backlog_command: str = ""
    mq_backlog_namesrv: str = "mqnamesrv:9876"
    mq_watchdog_idle_seconds: float = 300.0
    mq_watchdog_poll_seconds: float = 5.0
    mq_watchdog_error_threshold: int = 3
    mq_watchdog_max_rebuild_failures: int = 3
    # Canary heartbeat: one event_type=canary message per consumed topic every
    # interval; no canary for `timeout` means a silent (routing) stall. This is
    # SDK-only and always available (unlike the mqadmin backlog probe).
    mq_canary_interval_seconds: float = 60.0
    mq_canary_timeout_seconds: float = 180.0
    # /healthz.outbox: pending outbox rows older than 2 minutes above this
    # count mark the fragment `degraded` (never a non-200 healthz).
    outbox_alert_threshold: int = 100
    # Tier B (query.completed/failed/slow) is direct, best-effort send. Off by
    # default so local/test deployments without a broker never pay three
    # backoff attempts per turn; enable where the proxy is reachable.
    mq_business_events_enabled: bool = False

    # -- export workflow (M3) --------------------------------------------
    # Temporal runs against the same PostgreSQL instance in its own database
    # (``temporal``), created by deploy/postgres/init-temporal.sql. The client
    # connects lazily; an unreachable cluster surfaces as 503, never a hang.
    temporal_host: str = "127.0.0.1:7233"
    temporal_namespace: str = "smart-query"
    temporal_task_queue: str = "smq-export"
    temporal_connect_timeout_seconds: float = 2.0
    # Page size is a *request ceiling*: the safety layer still clamps every
    # page query to its own MAX_LIMIT (5000), so 50000 is never exceeded.
    export_page_size_default: int = 1000
    export_page_size_max: int = 5000
    # Whole-job ceiling: refuse absurd exports before starting a workflow.
    export_max_rows: int = 1_000_000
    # The synchronous path's 20s cap is deliberately NOT a settings field; see
    # app/export/service.py (SYNC_EXECUTION_HARD_TIMEOUT_SECONDS).

    # -- object storage (M3) ---------------------------------------------
    # Default is MinIO/S3. Credentials come from ``secret_ref`` (same resolver
    # as datasources: env:VAR / k8s-file: with JSON access/secret keys) and are
    # never logged or returned.
    storage_endpoint_url: str | None = None
    storage_bucket: str = "smq-exports"
    storage_region: str = "us-east-1"
    storage_secret_ref: str | None = None
    # Presigned download URLs live 15 minutes; the progress endpoint re-signs
    # on every read, so a client holding an expired URL just polls again.
    storage_presign_ttl_seconds: int = 900

    # -- bootstrap seed --------------------------------------------------
    bootstrap_tenant_code: str = "default"
    bootstrap_tenant_name: str = "Default Tenant"
    bootstrap_admin_email: str = "admin@smq.io"
    bootstrap_admin_display_name: str = "Super Admin"
    bootstrap_admin_password: SecretStr = SecretStr("ChangeMe123!")
    bootstrap_on_startup: bool = True

    # -- http ------------------------------------------------------------
    # NoDecode keeps "a,b" working instead of forcing JSON for env vars.
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    admin_port: int = 8001
    query_port: int = 8002
    admin_router_prefix: str = "/api/v1/admin"
    query_router_prefix: str = "/api/v1/query"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("database_url")
    @classmethod
    def _require_async_driver(cls, value: str) -> str:
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        return value

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    """Return process-wide settings (cached)."""
    return Settings()
