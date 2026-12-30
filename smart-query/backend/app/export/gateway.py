"""Lazy Temporal client and the small surface query-svc needs.

Connecting eagerly at process start would make the whole data plane depend on
Temporal; instead the client is created on first export that needs a workflow.
Connection failures map to the system-capacity 503 (``SMQ-SYS-001``), never a
500 and never an unbounded hang.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from temporalio.client import Client

from app.core.config import Settings
from app.core.errors import DependencyUnavailableError
from app.core.logging import get_logger
from app.export.workflow import WORKFLOW_NAME

logger = get_logger(__name__)

WORKFLOW_ID_PREFIX = "smq-export"


class TemporalGateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: Client | None = None
        self._lock = asyncio.Lock()

    async def client(self) -> Client:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                try:
                    async with asyncio.timeout(self.settings.temporal_connect_timeout_seconds):
                        self._client = await Client.connect(
                            self.settings.temporal_host,
                            namespace=self.settings.temporal_namespace,
                        )
                except Exception as exc:
                    logger.warning(
                        "temporal_connect_failed",
                        host=self.settings.temporal_host,
                        error=type(exc).__name__,
                    )
                    raise DependencyUnavailableError(
                        "Export orchestration is temporarily unavailable",
                        details={"reason": "temporal_unavailable", "retryable": True},
                    ) from exc
        return self._client

    async def start_export(self, *, task_id: uuid.UUID, payload: dict[str, Any]) -> str:
        client = await self.client()
        workflow_id = f"{WORKFLOW_ID_PREFIX}-{task_id}"
        try:
            handle = await client.start_workflow(
                WORKFLOW_NAME,
                payload,
                id=workflow_id,
                task_queue=self.settings.temporal_task_queue,
            )
        except Exception as exc:
            logger.warning("temporal_start_workflow_failed", error=type(exc).__name__)
            raise DependencyUnavailableError(
                "Export orchestration is temporarily unavailable",
                details={"reason": "temporal_unavailable", "retryable": True},
            ) from exc
        return handle.id

    async def close(self) -> None:
        self._client = None


def system_capacity_error(reason: str) -> DependencyUnavailableError:
    return DependencyUnavailableError(
        "A required system dependency is unavailable",
        details={"reason": reason, "retryable": True},
    )


__all__ = ["WORKFLOW_ID_PREFIX", "TemporalGateway", "system_capacity_error"]
