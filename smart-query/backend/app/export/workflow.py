"""Deterministic Temporal workflow for CSV export.

The workflow only sequences activities and carries a small state machine; it
performs **no** network, database, storage or clock access. All I/O lives in
``app.export.activities``. A whole-job rerun is safe because every activity is
idempotent (parts overwritten per ``turn_id + page_no``, finalize reuses an
existing object).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from app.core.errors import ErrorCode
    from app.export import activities

WORKFLOW_NAME = "ExportQueryWorkflow"

# Errors that must never be retried by Temporal: retrying cannot fix a revoked
# permission, an invalid statement or a changed release snapshot.
NON_RETRYABLE_TYPES: list[str] = [
    str(ErrorCode.PERMISSIONS_CHANGED),
    str(ErrorCode.PERMISSION_DENIED),
    str(ErrorCode.SQL_VALIDATION_FAILED),
    str(ErrorCode.SQL_FORBIDDEN),
    str(ErrorCode.VALIDATION_FAILED),
    str(ErrorCode.NOT_FOUND),
    str(ErrorCode.RELEASE_NOT_FOUND),
]

_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=4,
    non_retryable_error_types=NON_RETRYABLE_TYPES,
)

_FAILURE_RETRY = RetryPolicy(maximum_attempts=3)


def _error_code(err: BaseException) -> tuple[str, str]:
    cause = getattr(err, "cause", None)
    code = getattr(cause, "type", None) or getattr(err, "type", None) or "SMQ-COMMON-500"
    message = getattr(cause, "message", None) or str(err)
    return str(code), str(message)[:2000]


@workflow.defn(name=WORKFLOW_NAME)
class ExportQueryWorkflow:
    """plan_pages -> per page (fetch_page -> write_csv_chunk) -> finalize."""

    @workflow.run
    async def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = str(payload["task_id"])
        base = {"task_id": task_id, "tenant_id": payload.get("tenant_id")}
        try:
            plan = await workflow.execute_activity(
                activities.plan_pages,
                base,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=_ACTIVITY_RETRY,
            )
            pages_total = int(plan.get("pages_total") or 0)
            page_size = int(payload.get("page_size") or plan.get("page_size") or 1000)

            for page_no in range(1, pages_total + 1):
                page = await workflow.execute_activity(
                    activities.fetch_page,
                    {**base, "page_no": page_no, "page_size": page_size},
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=_ACTIVITY_RETRY,
                )
                await workflow.execute_activity(
                    activities.write_csv_chunk,
                    {
                        **base,
                        "page_no": page_no,
                        "columns": page.get("columns") or [],
                        "rows": page.get("rows") or [],
                    },
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=_ACTIVITY_RETRY,
                )

            return await workflow.execute_activity(
                activities.finalize,
                base,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=_ACTIVITY_RETRY,
            )
        except ActivityError as err:
            code, message = _error_code(err)
            try:
                await workflow.execute_activity(
                    activities.mark_failed,
                    {**base, "error_code": code, "error_message": message},
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=_FAILURE_RETRY,
                )
            except Exception:  # pragma: no cover - best effort; workflow still fails
                workflow.logger.warning("export_mark_failed_activity_failed", code=code)
            raise


WORKFLOWS = [ExportQueryWorkflow]

__all__ = ["NON_RETRYABLE_TYPES", "WORKFLOWS", "WORKFLOW_NAME", "ExportQueryWorkflow"]
