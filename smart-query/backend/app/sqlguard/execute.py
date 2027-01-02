"""The one guarded SQL execution entry point.

Every data-plane feature that executes SQL (question answering, export,
evaluation, ad-hoc datasource SQL and future routes) calls
:func:`execute_guarded_sql`.  It runs the safety layer first and only then
hands the rewritten statement to the adapter's low-level ``run_select``.  No
route or service may call ``run_select`` directly; ``tests/test_sqlguard.py``
asserts this with an AST whitelist scan (and that ``run_select`` has exactly
one definition).

Execution-side guarantees enforced here, independent of the adapter:

* **SELECT whitelist** — the rendered statement is re-parsed and must still be
  a query (``exp.Query``); a rewrite bug cannot smuggle in DDL/DML.
* **Forced LIMIT** — the safety layer always sets ``limit`` (default 200, hard
  cap 5000); the adapter receives it as its row cap.
* **Statement timeout** — callers pass ``statement_timeout_seconds`` (from
  ``SMQ_DATASOURCE_COMMAND_TIMEOUT_SECONDS``); the adapter call is cancelled
  when it elapses.
* **Read-only transactions** — owned by the adapters (asyncpg read-only tx /
  MySQL ``READ ONLY`` session, e.g. ``app/datasources/pg.py``).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from app.core.errors import DatasourceTimeoutError, SqlValidationError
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
    offset: int = 0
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
            "offset": self.offset,
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
        }


def assert_select_only(sql: str, dialect: Dialect) -> None:
    """Reject anything the safety layer should already have rejected.

    Defence in depth for the execution edge: parse the *rendered* statement and
    require a query node.  This also catches a future rewrite bug that emits a
    non-SELECT, before it can reach the datasource.
    """
    try:
        import sqlglot
        from sqlglot import exp

        statement = sqlglot.parse_one(sql, read="postgres" if dialect == "pg" else dialect)
    except Exception as exc:  # sqlglot raises many parse error types
        raise SqlValidationError(
            "Guarded SQL could not be re-parsed",
            details={"rule": "select_whitelist", "reason": "parse_failed"},
        ) from exc
    if not isinstance(statement, exp.Query):
        raise SqlValidationError(
            "Only SELECT statements may be executed",
            details={"rule": "select_whitelist", "reason": type(statement).__name__},
        )


async def execute_guarded_sql(
    snapshot: Snapshot | dict[str, Any],
    principal: GuardPrincipal,
    sql: str,
    dialect: Dialect,
    params: tuple[Any, ...] | None = None,
    row_limit: int | None = None,
    *,
    executor: SelectExecutor,
    offset: int = 0,
    statement_timeout_seconds: float | None = None,
) -> SqlExecution:
    """Validate/rewrite ``sql`` and execute it through ``executor`` exactly once.

    A rejected statement never reaches the adapter.  The adapter receives the
    guarded SQL, its bound parameters and the LIMIT chosen by the safety layer,
    so LIMIT and SELECT restrictions cannot be bypassed at the execution edge.

    ``params`` supports callers that bind their own placeholders.  Row filters
    add their own placeholders during rewriting, so mixing caller parameters
    with row-filter parameters is rejected rather than silently mis-numbered.
    ``offset`` is only meaningful for paged export and is rendered on the outer
    query.
    """
    caller_params = tuple(params or ())
    guarded = guard_sql(
        sql,
        dialect,
        snapshot,
        principal,
        row_limit=row_limit,
        offset=offset,
        allow_parameters=bool(caller_params),
    )
    # The guard renders the caller's own placeholders as ``None`` *sentinels*
    # (their real values live in caller_params) and appends any row-filter
    # parameters after them.  A bare [None] is therefore the caller's own
    # placeholder, not a row-filter parameter, so it must not be treated as a
    # conflict (F1 follow-up L1).  Only real row-filter parameters (records
    # beyond the caller's placeholders) conflict with caller parameters.
    row_filter_params = guarded.params[len(caller_params) :] if caller_params else []
    if caller_params and row_filter_params:
        raise SqlValidationError(
            "Caller parameters cannot be combined with row-filter parameters",
            details={"rule": "parameter_conflict", "reason": "row_filters_present"},
        )
    assert_select_only(guarded.sql, dialect)
    # Replace the caller-placeholder sentinels with the caller's values and
    # append any (non-conflicting) row-filter parameters after them.
    bound = [*caller_params, *row_filter_params] if caller_params else guarded.params or []

    if statement_timeout_seconds is not None and statement_timeout_seconds > 0:
        try:
            async with asyncio.timeout(statement_timeout_seconds):
                result = await executor.run_select(
                    guarded.sql, tuple(bound), row_limit=guarded.limit
                )
        except TimeoutError as exc:
            raise DatasourceTimeoutError(
                "Statement exceeded the execution timeout",
                details={
                    "reason": "statement_timeout",
                    "timeout_seconds": statement_timeout_seconds,
                },
            ) from exc
    else:
        result = await executor.run_select(guarded.sql, tuple(bound), row_limit=guarded.limit)

    return SqlExecution(
        sql=guarded.sql,
        params=list(bound),
        applied_policies=guarded.applied_policies,
        warnings=guarded.warnings,
        limit=guarded.limit,
        offset=offset,
        columns=result.columns,
        rows=result.rows,
        truncated=result.truncated,
    )
