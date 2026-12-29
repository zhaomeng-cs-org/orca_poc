"""Export REST contracts (create + progress)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ExportStatus = Literal["pending", "running", "succeeded", "failed"]
ExportFormat = Literal["csv"]


class ExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: uuid.UUID
    # The caller echoes the guarded SQL it received in the `sql_checked`
    # event. It is never trusted: the safety layer and the per-page permission
    # recheck run again server-side.
    sql_text: str = Field(min_length=1, max_length=100_000)
    sql_ir_hash: str | None = Field(default=None, min_length=64, max_length=64)
    format: ExportFormat = "csv"
    page_size: int = Field(default=1000, ge=1, le=5000)


class ExportRead(BaseModel):
    task_id: uuid.UUID
    status: ExportStatus
    format: ExportFormat
    pages_done: int
    pages_total: int | None
    bytes: int
    download_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class ExportLaunch(ExportRead):
    workflow_id: str | None = None


__all__ = ["ExportCreate", "ExportFormat", "ExportLaunch", "ExportRead", "ExportStatus"]
