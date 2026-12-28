"""Deterministic row formatting for the rows_preview SSE event."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

from app.schemas.query import PreviewColumn
from app.sqlguard.execute import SqlExecution

PREVIEW_ROW_LIMIT = 200


def format_preview(
    execution: SqlExecution,
    *,
    limit: int = PREVIEW_ROW_LIMIT,
) -> tuple[list[PreviewColumn], list[list[Any]], int, bool]:
    """Format a guarded result for transport without losing numeric precision.

    ``row_count`` is the number of rows the executor actually returned; the
    preview keeps at most ``limit`` rows. A true total is not knowable without a
    second COUNT query, so the event exposes the executor's returned count and
    ``truncated`` states that the preview is shorter.
    """

    safe_limit = max(0, int(limit))
    columns = [
        PreviewColumn(
            name=name,
            type=_column_type(name, execution.rows),
        )
        for name in execution.columns
    ]
    rows = [
        [_json_value(row.get(name)) for name in execution.columns]
        for row in execution.rows[:safe_limit]
    ]
    row_count = len(execution.rows)
    truncated = bool(execution.truncated or row_count > safe_limit)
    return columns, rows, row_count, truncated


def _column_type(name: str, rows: list[dict[str, Any]]) -> str:
    for row in rows:
        value = row.get(name)
        if value is None:
            continue
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, int):
            return "integer"
        if isinstance(value, (float, Decimal)):
            return "number"
        if isinstance(value, datetime):
            return "timestamp"
        if isinstance(value, date):
            return "date"
        return "string"
    return "unknown"


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal):
        # Preserve the decimal scale exactly; never round-trip through float.
        return format(value, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    if isinstance(value, time):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


__all__ = ["PREVIEW_ROW_LIMIT", "format_preview"]
