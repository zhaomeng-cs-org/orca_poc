"""CSV rendering for export pages (UTF-8, BOM on the final object only)."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

# Excel and most Chinese-locale spreadsheet tools need the BOM to pick UTF-8.
UTF8_BOM = b"\xef\xbb\xbf"


def format_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def _write_rows(buffer: io.StringIO, columns: list[str], rows: list[dict[str, Any]]) -> None:
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([format_cell(row.get(column)) for column in columns])


def render_page(columns: list[str], rows: list[dict[str, Any]], *, header: bool) -> bytes:
    """One CSV chunk. Only the first part carries the header row."""
    buffer = io.StringIO()
    if header:
        csv.writer(buffer, lineterminator="\n").writerow(columns)
    _write_rows(buffer, columns, rows)
    return buffer.getvalue().encode("utf-8")


def compose_final(parts: list[bytes]) -> bytes:
    """Final object = BOM + header/first part + remaining parts."""
    return UTF8_BOM + b"".join(parts)


def row_count(data: bytes) -> int:
    """Count data lines in a rendered part (header excluded via caller flag)."""
    return sum(1 for line in data.splitlines() if line)


def csv_row_count(data: bytes, *, has_header: bool) -> int:
    lines = row_count(data)
    return max(0, lines - 1) if has_header else lines


__all__ = [
    "UTF8_BOM",
    "compose_final",
    "csv_row_count",
    "format_cell",
    "render_page",
]
