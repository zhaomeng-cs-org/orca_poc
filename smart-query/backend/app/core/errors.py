"""Unified error envelope, error-code catalogue and FastAPI handlers.

Every failure leaves the process as::

    {"error": {"code": "SMQ-AUTH-001", "message": "...", "details": {...}},
     "request_id": "..."}

``code`` is a stable, documented identifier clients can branch on; HTTP status
is only a coarse signal.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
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
    SERVICE_UNAVAILABLE = "SMQ-COMMON-503"
    # auth
    INVALID_CREDENTIALS = "SMQ-AUTH-001"
    TOKEN_MISSING = "SMQ-AUTH-002"
    TOKEN_INVALID = "SMQ-AUTH-003"
    TOKEN_EXPIRED = "SMQ-AUTH-004"
    PRINCIPAL_DISABLED = "SMQ-AUTH-005"
    PERMISSIONS_CHANGED = "SMQ-AUTH-006"
    # rbac
    PERMISSION_DENIED = "SMQ-RBAC-001"
    PERMISSION_CACHE_UNAVAILABLE = "SMQ-RBAC-002"
    # domain placeholders used from M1 onwards
    DATASOURCE_NOT_FOUND = "SMQ-CP-001"
    RELEASE_NOT_FOUND = "SMQ-CP-002"


class AppError(Exception):
    """Base class for all expected application errors."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR
    http_status: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_message: str = "Internal server error"

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        code: ErrorCode | None = None,
        http_status: int | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.details = details or {}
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
    default_message = "Permissions changed, please sign in again"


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


class PermissionCacheUnavailableError(ServiceUnavailableError):
    code = ErrorCode.PERMISSION_CACHE_UNAVAILABLE
    default_message = "Permission cache unavailable and strict mode is enabled"


def error_payload(
    *,
    code: ErrorCode,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": {"code": str(code), "message": message, "details": details or {}}
    }
    rid = request_id_ctx.get()
    if rid:
        payload["request_id"] = rid
    return payload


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

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=error_payload(
                code=ErrorCode.VALIDATION_FAILED,
                message="Request validation failed",
                details={"errors": exc.errors()},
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
