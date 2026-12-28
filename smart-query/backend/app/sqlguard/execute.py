"""The one guarded SQL execution entry point.

Every data-plane feature that executes SQL (question answering, export,
evaluation, ad-hoc datasource SQL and future routes) calls
:func:`execute_guarded_sql`.  It runs the safety layer first and only then
hands the rewritten statement to the adapter's low-level ``run_select``.  No
route or service may call ``run_select`` directly; ``tests/test_sqlguard.py``
asserts this with a source scan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from app.sqlguard.guard import Dialect, guard_sql
from app.sqlguard.snapshot import GuardPrincipal, Snapshot

if TYPE_CHECKING:
    from app.datasources.base import SelectResult


class SelectExecutor(Protocol):
    """The controlled low-level capability the guard is allowed to drive."""

    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> SelectResult: ...


@dataclass(slots=True)
class SqlExecution:
    """Guarded statement plus the rows returned by the adapter."""

    sql: str
    params: list[Any] = field(default_factory=list)
    applied_policies: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limit: int = 0
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sql": self.sql,
            "params": self.params,
            "applied_policies": self.applied_policies,
            "warnings": self.warnings,
            "limit": self.limit,
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
        }


async def execute_guarded_sql(
    sql: str,
    dialect: Dialect,
    snapshot: Snapshot | dict[str, Any],
    principal: GuardPrincipal,
    executor: SelectExecutor,
) -> SqlExecution:
    """Validate/rewrite ``sql`` and execute it through ``executor`` exactly once.

    A rejected statement never reaches the adapter.  The adapter receives the
    guarded SQL, its bound parameters and the LIMIT chosen by the safety layer,
    so LIMIT and SELECT restrictions cannot be bypassed at the execution edge.
    """
    guarded = guard_sql(sql, dialect, snapshot, principal)
    result = await executor.run_select(
        guarded.sql,
        tuple(guarded.params),
        row_limit=guarded.limit,
    )
    return SqlExecution(
        sql=guarded.sql,
        params=guarded.params,
        applied_policies=guarded.applied_policies,
        warnings=guarded.warnings,
        limit=guarded.limit,
        columns=result.columns,
        rows=result.rows,
        truncated=result.truncated,
    )
