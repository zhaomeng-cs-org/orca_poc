"""SQL guard entry point: parse, validate (Layer 1), rewrite (Layer 2), write back."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.core.errors import AppError, SqlValidationError
from app.sqlguard import doris, pg
from app.sqlguard.ir import SqlGuardParseError, sql_snippet
from app.sqlguard.rewrite import apply_column_masks, apply_limit, apply_row_filters
from app.sqlguard.snapshot import GuardPrincipal, Snapshot
from app.sqlguard.validate import validate_query

Dialect = Literal["pg", "doris"]


@dataclass(slots=True)
class GuardResult:
    sql: str
    params: list[Any] = field(default_factory=list)
    applied_policies: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limit: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "sql": self.sql,
            "params": self.params,
            "applied_policies": self.applied_policies,
            "warnings": self.warnings,
            "limit": self.limit,
        }


def guard_sql(
    sql: str,
    dialect: Dialect,
    snapshot: Snapshot | dict[str, Any],
    principal: GuardPrincipal,
    *,
    row_limit: int | None = None,
    offset: int | None = None,
    allow_parameters: bool = False,
) -> GuardResult:
    """Validate and rewrite one SELECT, or raise a structured SMQ-DP error."""
    view = snapshot if isinstance(snapshot, Snapshot) else Snapshot.from_dict(snapshot)
    parser = pg if dialect == "pg" else doris
    try:
        query = parser.parse(sql)
        warnings: list[str] = []
        validate_query(query, view, warnings=warnings, allow_parameters=allow_parameters)

        policies: list[dict[str, Any]] = []
        policies.extend(
            item.as_dict() for item in apply_column_masks(query, view, warnings=warnings)
        )
        policies.extend(item.as_dict() for item in apply_row_filters(query, view, principal))
        policies.extend(
            item.as_dict()
            for item in apply_limit(
                query,
                warnings=warnings,
                row_limit=row_limit,
                offset=offset,
            )
        )

        # Layer 1 runs again so the rewritten tree cannot introduce a new hole.
        validate_query(query, view, warnings=warnings, allow_parameters=True)
        rendered, params = parser.dump(query)
        assert query.limit is not None  # apply_limit always sets the cap
        return GuardResult(
            sql=rendered,
            params=params,
            applied_policies=policies,
            warnings=warnings,
            limit=query.limit,
        )
    except SqlGuardParseError as exc:
        raise SqlValidationError(
            exc.message,
            details={
                "rule": exc.rule,
                "location": exc.location,
                "snippet": sql_snippet(sql),
            },
        ) from None
    except AppError as exc:
        exc.details.setdefault("snippet", sql_snippet(sql))
        raise
