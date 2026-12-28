"""Read-only audit query log contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditQueryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None
    session_id: uuid.UUID | None
    turn_id: uuid.UUID | None
    action: str
    status: str
    resource_type: str | None
    resource_id: str | None
    ip_address: str | None
    user_agent: str | None
    detail: dict[str, Any]
    occurred_at: datetime


class AuditQueryList(BaseModel):
    items: list[AuditQueryRead]
    total: int
    limit: int
    offset: int
