"""Standalone export worker.

Run:  uv run python -m app.export.worker

It connects to Temporal (``SMQ_TEMPORAL_HOST`` / ``SMQ_TEMPORAL_NAMESPACE``),
polls ``SMQ_TEMPORAL_TASK_QUEUE`` (default ``smq-export``) and executes the
``ExportQueryWorkflow`` with its activities. The worker owns its own DB engine
and storage client; it never imports the ASGI app.
"""

from __future__ import annotations

import asyncio

from temporalio.client import Client
from temporalio.worker import Worker

from app.core.config import get_settings
from app.core.db import create_engine, create_session_factory
from app.core.logging import configure_logging, get_logger
from app.core.preload import preload_background_thread_imports
from app.export.activities import ACTIVITIES, ExportDependencies, configure
from app.export.storage import build_storage
from app.export.workflow import WORKFLOWS

logger = get_logger(__name__)


async def main() -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, json_logs=settings.log_json)
    # Temporal runs blocking work on worker threads; preload on the main
    # thread first (ADR-0007: docs/adr/ADR-0007-background-thread-import-preload.md).
    preload_background_thread_imports()
    engine = create_engine(settings, service_name="smq-export-worker")
    session_factory = create_session_factory(engine)
    try:
        configure(
            ExportDependencies(
                settings=settings,
                session_factory=session_factory,
                storage=build_storage(settings),
            )
        )
        client = await Client.connect(
            settings.temporal_host,
            namespace=settings.temporal_namespace,
        )
        worker = Worker(
            client,
            task_queue=settings.temporal_task_queue,
            workflows=WORKFLOWS,
            activities=ACTIVITIES,
        )
        logger.info(
            "export_worker_started",
            temporal_host=settings.temporal_host,
            namespace=settings.temporal_namespace,
            task_queue=settings.temporal_task_queue,
        )
        await worker.run()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
