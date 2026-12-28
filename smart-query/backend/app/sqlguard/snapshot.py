"""Read-only view over an M1 release snapshot for the SQL guard.

The guard never queries the database: everything it needs is frozen in the
release snapshot.  These small dataclasses normalise the JSON shape once so
validation and rewriting can work with typed, immutable lookups.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class SnapshotTable:
    id: str
    table_name: str
    is_visible: bool = True
    tenant_filter_column: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotColumn:
    id: str
    table_id: str
    column_name: str
    pii_level: str = "L0"
    mask_rule: str | None = None
    is_visible: bool = True


@dataclass(frozen=True, slots=True)
class RowFilter:
    table_id: str
    table_name: str
    column: str


@dataclass(frozen=True, slots=True)
class ColumnMask:
    column_id: str
    table_id: str
    table_name: str
    column_name: str
    pii_level: str
    mask_rule: str | None


@dataclass(slots=True)
class Snapshot:
    tables: dict[str, SnapshotTable] = field(default_factory=dict)
    columns_by_table: dict[str, tuple[SnapshotColumn, ...]] = field(default_factory=dict)
    row_filters: tuple[RowFilter, ...] = ()
    column_masks: tuple[ColumnMask, ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Snapshot:
        tables: dict[str, SnapshotTable] = {}
        for raw in payload.get("tables") or []:
            table = SnapshotTable(
                id=str(raw.get("id", "")),
                table_name=str(raw.get("table_name", "")),
                is_visible=bool(raw.get("is_visible", True)),
                tenant_filter_column=(
                    str(raw["tenant_filter_column"]) if raw.get("tenant_filter_column") else None
                ),
            )
            if table.table_name:
                tables[table.table_name] = table

        columns: dict[str, list[SnapshotColumn]] = {name: [] for name in tables}
        for raw in payload.get("columns") or []:
            table_id = str(raw.get("table_id", ""))
            table_name = next(
                (name for name, table in tables.items() if table.id == table_id),
                None,
            )
            if table_name is None:
                continue
            columns[table_name].append(
                SnapshotColumn(
                    id=str(raw.get("id", "")),
                    table_id=table_id,
                    column_name=str(raw.get("column_name", "")),
                    pii_level=str(raw.get("pii_level", "L0")),
                    mask_rule=(str(raw["mask_rule"]) if raw.get("mask_rule") else None),
                    is_visible=bool(raw.get("is_visible", True)),
                )
            )

        policy = payload.get("access_policy") or {}
        row_filters: list[RowFilter] = []
        for raw in policy.get("row_filters") or []:
            table_id = str(raw.get("table_id", ""))
            table_name = str(raw.get("table_name", ""))
            column = raw.get("column")
            if not table_name or not column:
                continue
            row_filters.append(
                RowFilter(
                    table_id=table_id,
                    table_name=table_name,
                    column=str(column),
                )
            )

        column_masks: list[ColumnMask] = []
        for raw in policy.get("column_masks") or []:
            table_name = str(raw.get("table_name", ""))
            column_name = str(raw.get("column_name", ""))
            if not table_name or not column_name:
                continue
            column_masks.append(
                ColumnMask(
                    column_id=str(raw.get("column_id", "")),
                    table_id=str(raw.get("table_id", "")),
                    table_name=table_name,
                    column_name=column_name,
                    pii_level=str(raw.get("pii_level", "L0")),
                    mask_rule=(str(raw["mask_rule"]) if raw.get("mask_rule") else None),
                )
            )

        return cls(
            tables=tables,
            columns_by_table={name: tuple(items) for name, items in columns.items()},
            row_filters=tuple(row_filters),
            column_masks=tuple(column_masks),
        )

    def table(self, name: str) -> SnapshotTable | None:
        return self.tables.get(name)

    def visible(self, name: str) -> bool:
        table = self.table(name)
        return table is not None and table.is_visible

    def columns(self, table_name: str) -> tuple[SnapshotColumn, ...]:
        """Return only columns the release exposes to the data plane."""
        return tuple(
            column for column in self.columns_by_table.get(table_name, ()) if column.is_visible
        )

    def column(self, table_name: str, column_name: str) -> SnapshotColumn | None:
        for column in self.columns(table_name):
            if column.column_name == column_name:
                return column
        return None

    def row_filter(self, table_name: str) -> RowFilter | None:
        for item in self.row_filters:
            if item.table_name == table_name:
                return item
        return None

    def column_mask(self, table_name: str, column_name: str) -> ColumnMask | None:
        for item in self.column_masks:
            if item.table_name == table_name and item.column_name == column_name:
                return item
        return None


class GuardPrincipal(Protocol):
    """The only principal field the guard needs; ``Principal`` satisfies it."""

    tenant_id: uuid.UUID
