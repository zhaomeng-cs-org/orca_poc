"""Datasource registration contracts (no credential material in any model)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from app.datasources.availability import query_availability

Dialect = Literal["pg", "doris"]
DatasourceStatus = Literal["unknown", "ok", "failed"]
VerificationStatus = Literal["verified", "unverified"]

CODE_PATTERN = r"^[a-z][a-z0-9_-]{1,63}$"


class _ConnectionFields(BaseModel):
    """Shared connection coordinates; credentials are referenced, never inline."""

    model_config = ConfigDict(extra="forbid")

    dialect: Dialect = Field(description="pg 或 doris")
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    database_name: str = Field(min_length=1, max_length=128)
    schema_name: str | None = Field(default=None, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    secret_ref: str = Field(
        min_length=1,
        max_length=255,
        description="secret 引用（env:VAR 或 k8s-file:/path），绝不接受明文密码",
        examples=["env:SMQ_DATASOURCE_MAIN"],
    )


class DatasourceCreate(_ConnectionFields):
    code: str = Field(pattern=CODE_PATTERN, description="租户内唯一的数据源代码")
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)


class DatasourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, pattern=CODE_PATTERN)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    dialect: Dialect | None = None
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str | None = Field(default=None, min_length=1, max_length=128)
    schema_name: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    secret_ref: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=512)


class DatasourceTestRequest(_ConnectionFields):
    """Ad-hoc connectivity probe for config that has not been saved yet."""


class DatasourceRead(BaseModel):
    """API representation; deliberately has no password/credential field."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    dialect: Dialect
    host: str
    port: int
    database_name: str
    schema_name: str | None
    username: str
    secret_ref: str
    readonly_probe_json: dict[str, Any] | None
    status: DatasourceStatus
    verification_status: VerificationStatus = "unverified"
    # Server-computed from verification status + the most recent probe result.
    # Deliberately absent from the write models (which forbid extras), so a
    # client can never set it.
    #: Most recent time all checks passed (real-instance verification);
    #: ``None`` until a verification run sets it. Distinct from last_tested_at.
    verified_at: datetime | None = None
    query_available: bool = False
    unavailable_reason: Literal["datasource_unverified", "datasource_probe_failed"] | None = None
    last_tested_at: datetime | None
    description: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_datasource(cls, datasource: Any) -> DatasourceRead:
        available, reason = query_availability(datasource)
        return cls.model_validate(datasource).model_copy(
            update={"query_available": available, "unavailable_reason": reason}
        )


class DatasourceList(BaseModel):
    items: list[DatasourceRead]
    total: int
    limit: int
    offset: int


class ProbeDetails(BaseModel):
    """Per-dialect read-only probe facts.

    ``tx_readonly`` is PG-only and ``grants_ok``/``grant_reason`` are
    Doris-only; a ``None`` value means the dialect does not depend on that
    axis (Doris proves read-only from the account grants, see
    app/datasources/doris.py).  ``None`` axes are omitted from the JSON
    response so each dialect only reports the axes it can prove.
    """

    select_ok: bool
    write_rejected: bool
    tx_readonly: bool | None = None
    grants_ok: bool | None = None
    grant_reason: str | None = None

    @model_serializer(mode="wrap")
    def _omit_none_axes(self, handler: Any) -> dict[str, Any]:
        # Drop inapplicable dialect axes (None values) so each dialect only
        # reports the axes it can prove (e.g. no tx_readonly on Doris, no
        # grants_* on PG).
        dumped = handler(self)
        return {key: value for key, value in dumped.items() if value is not None}


class ProbeResponse(BaseModel):
    ok: bool
    latency_ms: float
    server_version: str
    probe: ProbeDetails


class VerificationCheck(BaseModel):
    """One smoke check in a datasource verification run."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(description="stable check key, e.g. connect / select_1 / write_rejected")
    label: str = Field(description="human-readable check name")
    status: Literal["pass", "fail", "skipped"]
    detail: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


class VerificationResponse(BaseModel):
    """Result of POST /datasources/{id}/verify."""

    verification_status: VerificationStatus = "unverified"
    checks: list[VerificationCheck]
    verified_at: datetime | None
    failed_keys: list[str] = Field(default_factory=list, description="keys that are not pass")


__all__ = [
    "DatasourceCreate",
    "DatasourceList",
    "DatasourceRead",
    "DatasourceStatus",
    "DatasourceTestRequest",
    "DatasourceUpdate",
    "Dialect",
    "ProbeDetails",
    "ProbeResponse",
    "VerificationCheck",
    "VerificationResponse",
    "VerificationStatus",
]
