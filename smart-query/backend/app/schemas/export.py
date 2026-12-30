"""Export REST contracts (create + progress)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ExportStatus = Literal["pending", "running", "succeeded", "failed"]
ExportFormat = Literal["csv"]


class ExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: uuid.UUID
    # The server resolves the guarded SQL from the turn's ``dp_query_sql`` row
    # and re-runs the safety layer. Client-supplied SQL is rejected (422).
    format: ExportFormat = "csv"
    page_size: int = Field(default=1000, ge=1, le=5000)


class ExportProgress(BaseModel):
    """List/launch surface: re-guard status only, never the full diff."""

    task_id: uuid.UUID
    status: ExportStatus
    format: ExportFormat
    pages_done: int
    pages_total: int | None
    bytes: int
    download_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    #: The current safety layer re-guarded the turn's draft SQL at export time
    #: and produced a different statement than the audited ``rewritten_sql``.
    #: The export still proceeds; per-page executed SQL is audited separately.
    re_guarded: bool
    created_at: datetime
    updated_at: datetime


class ExportRead(ExportProgress):
    """Detail surface (``GET /exports/{id}``): includes the bounded diff."""

    #: before/after SQL are each truncated to 4 KiB server-side; the payload
    #: carries ``truncated=true`` rather than leaking an unbounded statement.
    policy_diff: dict[str, Any] | None = None


class ExportLaunch(ExportProgress):
    workflow_id: str | None = None


__all__ = [
    "ExportCreate",
    "ExportFormat",
    "ExportLaunch",
    "ExportProgress",
    "ExportRead",
    "ExportStatus",
]
