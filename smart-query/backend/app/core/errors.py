"""Unified error envelope, error-code catalogue and FastAPI handlers.

Every non-2xx response — from both admin-svc and query-svc — uses the same
envelope::

    {"error": {"code": "SMQ-AUTH-006",
               "message": "Permissions changed...",
               "trace_id": "…",
               "details": {"reason": "perm_changed"}}}

``code`` is a stable identifier clients branch on; ``trace_id`` equals the
``X-Request-ID`` response header. Validation failures put structured entries in
``details.field_errors`` (``field`` / ``message`` / ``type``) instead of leaking
Pydantic's raw error objects.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any, ClassVar

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as SqlAlchemyTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger, request_id_ctx

logger = get_logger(__name__)


class ErrorCode(StrEnum):
    """Stable error codes grouped by domain."""

    # generic
    INTERNAL_ERROR = "SMQ-COMMON-500"
    VALIDATION_FAILED = "SMQ-COMMON-422"
    NOT_FOUND = "SMQ-COMMON-404"
    METHOD_NOT_ALLOWED = "SMQ-COMMON-405"
    PAYLOAD_TOO_LARGE = "SMQ-COMMON-413"
    UNSUPPORTED_MEDIA_TYPE = "SMQ-COMMON-415"
    SERVICE_UNAVAILABLE = "SMQ-COMMON-503"
    # system capacity
    DB_POOL_TIMEOUT = "SMQ-SYS-001"
    IMPORT_CONCURRENCY_LIMIT = "SMQ-SYS-002"
    # auth (token lifecycle)
    INVALID_CREDENTIALS = "SMQ-AUTH-001"
    TOKEN_MISSING = "SMQ-AUTH-002"
    TOKEN_INVALID = "SMQ-AUTH-003"
    TOKEN_EXPIRED = "SMQ-AUTH-004"
    PRINCIPAL_DISABLED = "SMQ-AUTH-005"
    PERMISSIONS_CHANGED = "SMQ-AUTH-006"
    REFRESH_TOKEN_REVOKED = "SMQ-AUTH-007"
    INVALID_REFRESH_TOKEN = "SMQ-AUTH-008"
    # rbac
    PERMISSION_DENIED = "SMQ-RBAC-001"
    PERMISSION_CACHE_UNAVAILABLE = "SMQ-RBAC-002"
    # domain placeholders used from M1 onwards
    DATASOURCE_NOT_FOUND = "SMQ-CP-001"
    # datasource registration / probing
    DATASOURCE_CONNECTION_FAILED = "SMQ-DS-001"
    DATASOURCE_AUTH_FAILED = "SMQ-DS-002"
    DATASOURCE_TIMEOUT = "SMQ-DS-003"
    SECRET_UNRESOLVED = "SMQ-DS-004"
    DATASOURCE_PROBE_FAILED = "SMQ-DS-005"
    DATASOURCE_CONFLICT = "SMQ-DS-006"
    # semantic layer / metrics
    SEMANTIC_NOT_FOUND = "SMQ-SEM-001"
    SEMANTIC_CONFLICT = "SMQ-SEM-002"
    SEMANTIC_IMPORT_INVALID = "SMQ-SEM-003"
    SEMANTIC_VALIDATION_FAILED = "SMQ-SEM-004"
    # releases / activation
    RELEASE_NOT_FOUND = "SMQ-REL-001"
    RELEASE_STATE_INVALID = "SMQ-REL-002"
    RELEASE_GATE_FAILED = "SMQ-REL-003"
    RELEASE_ACTIVATION_CONFLICT = "SMQ-REL-004"
    RELEASE_NOT_ACTIVE = "SMQ-REL-005"
    RELEASE_IMMUTABLE = "SMQ-REL-006"
    # quota policies
    QUOTA_NOT_FOUND = "SMQ-QTA-001"
    QUOTA_CONFLICT = "SMQ-QTA-002"
    # agent configuration / prompt versions
    AGENT_NOT_FOUND = "SMQ-AGT-001"
    AGENT_CONFLICT = "SMQ-AGT-002"
    AGENT_IMMUTABLE = "SMQ-AGT-003"
    # data plane / SQL safety
    LLM_BUDGET_EXCEEDED = "SMQ-DP-004"
    SQL_EXECUTION_FAILED = "SMQ-DP-005"
    SQL_VALIDATION_FAILED = "SMQ-DP-003"
    SQL_FORBIDDEN = "SMQ-DP-006"
    QUOTA_EXCEEDED = "SMQ-DP-007"
    TURN_TIMEOUT = "SMQ-DP-008"


class AppError(Exception):
    """Base class for all expected application errors."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR
    http_status: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_message: str = "Internal server error"
    default_details: ClassVar[dict[str, Any]] = {}

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        code: ErrorCode | None = None,
        http_status: int | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.details = dict(details) if details is not None else dict(type(self).default_details)
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        super().__init__(self.message)


class UnauthorizedError(AppError):
    code = ErrorCode.TOKEN_MISSING
    http_status = status.HTTP_401_UNAUTHORIZED
    default_message = "Authentication required"


class InvalidTokenError(UnauthorizedError):
    code = ErrorCode.TOKEN_INVALID
    default_message = "Invalid access token"


class PermissionsChangedError(UnauthorizedError):
    code = ErrorCode.PERMISSIONS_CHANGED
    default_message = "Permissions changed, refresh the access token"
    default_details: ClassVar[dict[str, Any]] = {"reason": "perm_changed"}


class RefreshRevokedError(UnauthorizedError):
    code = ErrorCode.REFRESH_TOKEN_REVOKED
    default_message = "Refresh token has been revoked"


class InvalidRefreshTokenError(UnauthorizedError):
    code = ErrorCode.INVALID_REFRESH_TOKEN
    default_message = "Invalid refresh token"


class ForbiddenError(AppError):
    code = ErrorCode.PERMISSION_DENIED
    http_status = status.HTTP_403_FORBIDDEN
    default_message = "Permission denied"


class NotFoundError(AppError):
    code = ErrorCode.NOT_FOUND
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "Resource not found"


class ConflictError(AppError):
    http_status = status.HTTP_409_CONFLICT
    default_message = "Resource conflict"


class ServiceUnavailableError(AppError):
    code = ErrorCode.SERVICE_UNAVAILABLE
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE
    default_message = "Service temporarily unavailable"


class DbPoolTimeoutError(ServiceUnavailableError):
    code = ErrorCode.DB_POOL_TIMEOUT
    default_message = "Database connection pool exhausted"
    default_details: ClassVar[dict[str, Any]] = {
        "reason": "db_pool_timeout",
        "retryable": True,
    }


class DependencyUnavailableError(ServiceUnavailableError):
    """A required system dependency (Temporal, storage) is unreachable.

    Uses the system-capacity code ``SMQ-SYS-001`` (HTTP 503): the request was
    valid, capacity/dependency is the problem, and the client may retry.
    """

    code = ErrorCode.DB_POOL_TIMEOUT
    default_message = "A required system dependency is unavailable"
    default_details: ClassVar[dict[str, Any]] = {
        "reason": "dependency_unavailable",
        "retryable": True,
    }


class ImportConcurrencyLimitError(AppError):
    code = ErrorCode.IMPORT_CONCURRENCY_LIMIT
    http_status = status.HTTP_429_TOO_MANY_REQUESTS
    default_message = "Too many concurrent imports"
    default_details: ClassVar[dict[str, Any]] = {
        "reason": "import_concurrency_limit",
        "retryable": True,
    }


class PayloadTooLargeError(AppError):
    code = ErrorCode.PAYLOAD_TOO_LARGE
    http_status = status.HTTP_413_CONTENT_TOO_LARGE
    default_message = "Uploaded file is too large"


class UnsupportedMediaTypeError(AppError):
    code = ErrorCode.UNSUPPORTED_MEDIA_TYPE
    http_status = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    default_message = "Unsupported request content type"


class DatasourceConnectionError(AppError):
    code = ErrorCode.DATASOURCE_CONNECTION_FAILED
    http_status = status.HTTP_502_BAD_GATEWAY
    default_message = "Datasource connection failed"


class DatasourceAuthError(AppError):
    code = ErrorCode.DATASOURCE_AUTH_FAILED
    http_status = status.HTTP_502_BAD_GATEWAY
    default_message = "Datasource authentication failed"


class DatasourceTimeoutError(AppError):
    code = ErrorCode.DATASOURCE_TIMEOUT
    http_status = status.HTTP_502_BAD_GATEWAY
    default_message = "Datasource operation timed out"


class SecretUnresolvedError(AppError):
    code = ErrorCode.SECRET_UNRESOLVED
    http_status = status.HTTP_400_BAD_REQUEST
    default_message = "Datasource secret reference cannot be resolved"


class DatasourceProbeError(AppError):
    code = ErrorCode.DATASOURCE_PROBE_FAILED
    http_status = status.HTTP_502_BAD_GATEWAY
    default_message = "Datasource read-only probe failed"


class DatasourceUnavailableError(AppError):
    """The datasource exists but may not serve queries (no new error code).

    Reuses the generic 422 envelope; callers put the machine-readable cause in
    ``details.reason`` (``datasource_unverified`` / ``datasource_probe_failed``).
    """

    code = ErrorCode.VALIDATION_FAILED
    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "Datasource is not available for queries"


class DatasourceConflictError(AppError):
    code = ErrorCode.DATASOURCE_CONFLICT
    http_status = status.HTTP_409_CONFLICT
    default_message = "Datasource conflict"


class SemanticNotFoundError(AppError):
    code = ErrorCode.SEMANTIC_NOT_FOUND
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "Semantic resource not found"


class SemanticConflictError(AppError):
    code = ErrorCode.SEMANTIC_CONFLICT
    http_status = status.HTTP_409_CONFLICT
    default_message = "Semantic resource conflict"


class SemanticImportError(AppError):
    code = ErrorCode.SEMANTIC_IMPORT_INVALID
    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "Semantic import rejected"


class SemanticValidationError(AppError):
    code = ErrorCode.SEMANTIC_VALIDATION_FAILED
    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "Semantic validation failed"


class SqlValidationError(AppError):
    code = ErrorCode.SQL_VALIDATION_FAILED
    http_status = status.HTTP_400_BAD_REQUEST
    default_message = "SQL rejected by safety guard"


class SqlPermissionError(AppError):
    code = ErrorCode.SQL_FORBIDDEN
    http_status = status.HTTP_403_FORBIDDEN
    default_message = "SQL references data outside the released semantic layer"


class QuotaExceededError(AppError):
    code = ErrorCode.QUOTA_EXCEEDED
    http_status = status.HTTP_429_TOO_MANY_REQUESTS
    default_message = "Query quota exceeded"


class SqlExecutionError(AppError):
    code = ErrorCode.SQL_EXECUTION_FAILED
    http_status = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_message = "SQL execution failed"


class ReleaseNotFoundError(AppError):
    code = ErrorCode.RELEASE_NOT_FOUND
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "Release not found"


class ReleaseStateError(AppError):
    code = ErrorCode.RELEASE_STATE_INVALID
    http_status = status.HTTP_409_CONFLICT
    default_message = "Release state does not allow this operation"


class ReleaseGateError(AppError):
    code = ErrorCode.RELEASE_GATE_FAILED
    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "Release gate check failed"


class ReleaseActivationConflictError(AppError):
    code = ErrorCode.RELEASE_ACTIVATION_CONFLICT
    http_status = status.HTTP_409_CONFLICT
    default_message = "Release activation conflict"


class ReleaseNotActiveError(AppError):
    code = ErrorCode.RELEASE_NOT_ACTIVE
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "No active release for target"


class ReleaseImmutableError(AppError):
    code = ErrorCode.RELEASE_IMMUTABLE
    http_status = status.HTTP_409_CONFLICT
    default_message = "Published release is immutable"


class QuotaNotFoundError(AppError):
    code = ErrorCode.QUOTA_NOT_FOUND
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "Quota policy not found"


class QuotaConflictError(AppError):
    code = ErrorCode.QUOTA_CONFLICT
    http_status = status.HTTP_409_CONFLICT
    default_message = "Quota policy conflict"


class AgentNotFoundError(AppError):
    code = ErrorCode.AGENT_NOT_FOUND
    http_status = status.HTTP_404_NOT_FOUND
    default_message = "Agent or prompt resource not found"


class AgentConflictError(AppError):
    code = ErrorCode.AGENT_CONFLICT
    http_status = status.HTTP_409_CONFLICT
    default_message = "Agent or prompt version conflict"


class AgentImmutableError(AppError):
    code = ErrorCode.AGENT_IMMUTABLE
    http_status = status.HTTP_409_CONFLICT
    default_message = "Published agent or prompt version is immutable"


class PermissionCacheUnavailableError(ServiceUnavailableError):
    code = ErrorCode.PERMISSION_CACHE_UNAVAILABLE
    default_message = "Permission cache unavailable and strict mode is enabled"


def current_trace_id() -> str:
    return request_id_ctx.get() or uuid.uuid4().hex


def error_payload(
    *,
    code: ErrorCode,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": str(code),
            "message": message,
            "trace_id": current_trace_id(),
            "details": details or {},
        }
    }


def _field_errors(exc: RequestValidationError) -> list[dict[str, str]]:
    """Flatten Pydantic errors into ``{field, message, type}`` entries."""
    result: list[dict[str, str]] = []
    for error in exc.errors():
        location = error.get("loc", ())
        result.append(
            {
                "field": ".".join(str(part) for part in location),
                "message": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
        )
    return result


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        if exc.http_status >= 500:
            logger.error("app_error", code=str(exc.code), message=exc.message, exc_info=exc)
        else:
            logger.info("app_error", code=str(exc.code), message=exc.message)
        return JSONResponse(
            status_code=exc.http_status,
            content=error_payload(code=exc.code, message=exc.message, details=exc.details),
        )

    @app.exception_handler(SqlAlchemyTimeoutError)
    async def _pool_timeout_handler(_: Request, exc: SqlAlchemyTimeoutError) -> JSONResponse:
        # SQLAlchemy raises this when no pooled connection becomes available
        # within pool_timeout; it is capacity pressure, not a server bug.
        logger.warning("db_pool_timeout", error=str(exc))
        payload = DbPoolTimeoutError()
        return JSONResponse(
            status_code=payload.http_status,
            content=error_payload(
                code=payload.code,
                message=payload.message,
                details=payload.details,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=error_payload(
                code=ErrorCode.VALIDATION_FAILED,
                message="Request validation failed",
                details={"field_errors": _field_errors(exc)},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            status.HTTP_404_NOT_FOUND: ErrorCode.NOT_FOUND,
            status.HTTP_405_METHOD_NOT_ALLOWED: ErrorCode.METHOD_NOT_ALLOWED,
        }.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code=code, message=str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_error", error=str(exc))
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_payload(code=ErrorCode.INTERNAL_ERROR, message="Internal server error"),
        )
