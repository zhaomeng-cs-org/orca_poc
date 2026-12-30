"""Layer 2: row filters, column masking and LIMIT policy over the IR."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.sqlguard.ir import (
    Between,
    BinaryOp,
    Case,
    Cast,
    ColumnRef,
    Exists,
    Expr,
    Function,
    InExpr,
    InSubquery,
    IsNull,
    Like,
    Literal,
    Parameter,
    Query,
    Source,
    SubqueryExpr,
    SubquerySource,
    TableSource,
    TupleExpr,
    UnaryOp,
)
from app.sqlguard.snapshot import GuardPrincipal, Snapshot

DEFAULT_LIMIT = 200
MAX_LIMIT = 5000
MASK_VALUE = "***"


@dataclass(slots=True)
class AppliedPolicy:
    type: str
    detail: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, "detail": self.detail}


def apply_column_masks(
    query: Query,
    snapshot: Snapshot,
    *,
    warnings: list[str],
) -> list[AppliedPolicy]:
    policies: list[AppliedPolicy] = []
    seen: set[tuple[str, str]] = set()
    _rewrite_masks(
        query,
        snapshot,
        inherited_ctes=set(),
        outer_tables={},
        warnings=warnings,
        policies=policies,
        seen=seen,
    )
    return policies


def apply_row_filters(
    query: Query,
    snapshot: Snapshot,
    principal: GuardPrincipal,
) -> list[AppliedPolicy]:
    policies: list[AppliedPolicy] = []
    _rewrite_filters(
        query,
        snapshot,
        principal=principal,
        inherited_ctes=set(),
        policies=policies,
    )
    return policies


def apply_limit(
    query: Query,
    *,
    warnings: list[str],
    row_limit: int | None = None,
    offset: int | None = None,
) -> list[AppliedPolicy]:
    """Force a LIMIT (default 200, hard cap 5000) and an optional export OFFSET.

    ``row_limit`` is the page size chosen by a controlled caller (export); it
    is clamped to ``MAX_LIMIT`` rather than trusted. ``offset`` is only used by
    paged export jobs and is written on the outer query.
    """
    policies: list[AppliedPolicy] = []
    if offset is not None:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        query.offset = offset
    if row_limit is not None:
        cap = max(1, min(int(row_limit), MAX_LIMIT))
        query.limit = cap
        policies.append(
            AppliedPolicy("limit", {"limit": cap, "reason": "row_limit", "requested": row_limit})
        )
        return policies
    current = query.limit
    if current is None:
        query.limit = DEFAULT_LIMIT
        return [AppliedPolicy("limit", {"limit": DEFAULT_LIMIT, "reason": "default"})]
    if current > MAX_LIMIT:
        query.limit = MAX_LIMIT
        warnings.append(f"LIMIT {current} exceeds the maximum and was rewritten to {MAX_LIMIT}")
        return [
            AppliedPolicy(
                "limit",
                {"limit": MAX_LIMIT, "reason": "capped", "requested": current},
            )
        ]
    return []


def _rewrite_masks(
    query: Query,
    snapshot: Snapshot,
    *,
    inherited_ctes: set[str],
    outer_tables: dict[str, str],
    warnings: list[str],
    policies: list[AppliedPolicy],
    seen: set[tuple[str, str]],
) -> None:
    ctes = inherited_ctes | {item.name for item in query.ctes}
    local_tables = _local_tables(query, ctes)
    visible_tables = {**outer_tables, **local_tables}

    for item in query.columns:
        expr = _mask_expr(
            item.expr,
            snapshot,
            visible_tables,
            policies,
            seen,
            warnings,
        )
        if expr is not item.expr:
            if item.alias is None and isinstance(item.expr, ColumnRef):
                item.alias = item.expr.name
            item.expr = expr

    for cte in query.ctes:
        _rewrite_masks(
            cte.query,
            snapshot,
            inherited_ctes=inherited_ctes,
            outer_tables=outer_tables,
            warnings=warnings,
            policies=policies,
            seen=seen,
        )
    for source in _sources(query):
        if isinstance(source, SubquerySource):
            _rewrite_masks(
                source.query,
                snapshot,
                inherited_ctes=ctes,
                outer_tables=visible_tables,
                warnings=warnings,
                policies=policies,
                seen=seen,
            )
    for expr in _expression_slots(query):
        for subquery in _expr_queries(expr):
            _rewrite_masks(
                subquery,
                snapshot,
                inherited_ctes=ctes,
                outer_tables=visible_tables,
                warnings=warnings,
                policies=policies,
                seen=seen,
            )
    for part in query.unions:
        _rewrite_masks(
            part.query,
            snapshot,
            inherited_ctes=ctes,
            outer_tables=outer_tables,
            warnings=warnings,
            policies=policies,
            seen=seen,
        )


def _mask_expr(
    expr: Expr,
    snapshot: Snapshot,
    tables: dict[str, str],
    policies: list[AppliedPolicy],
    seen: set[tuple[str, str]],
    warnings: list[str],
) -> Expr:
    if isinstance(expr, ColumnRef):
        resolved = _resolve_mask(expr, snapshot, tables)
        if resolved is None:
            return expr
        table_name, column_name, pii_level, mask_rule = resolved
        key = (table_name, column_name)
        if key not in seen:
            seen.add(key)
            policies.append(
                AppliedPolicy(
                    "column_mask",
                    {
                        "table": table_name,
                        "column": column_name,
                        "pii_level": pii_level,
                        "mask_rule": mask_rule,
                    },
                )
            )
            warnings.append(f"column {table_name}.{column_name} masked for PII level {pii_level}")
        return Case(
            conditions=((IsNull(value=expr), Literal(None, "null")),),
            default=Literal(MASK_VALUE, "string"),
        )
    if isinstance(expr, Function):
        return Function(
            name=expr.name,
            args=tuple(
                _mask_expr(arg, snapshot, tables, policies, seen, warnings) for arg in expr.args
            ),
            distinct=expr.distinct,
            star=expr.star,
        )
    if isinstance(expr, BinaryOp):
        return BinaryOp(
            expr.op,
            _mask_expr(expr.left, snapshot, tables, policies, seen, warnings),
            _mask_expr(expr.right, snapshot, tables, policies, seen, warnings),
        )
    if isinstance(expr, UnaryOp):
        return UnaryOp(
            expr.op,
            _mask_expr(expr.operand, snapshot, tables, policies, seen, warnings),
        )
    if isinstance(expr, InExpr):
        return InExpr(
            _mask_expr(expr.value, snapshot, tables, policies, seen, warnings),
            tuple(
                _mask_expr(item, snapshot, tables, policies, seen, warnings) for item in expr.items
            ),
            expr.negated,
        )
    if isinstance(expr, Between):
        return Between(
            _mask_expr(expr.value, snapshot, tables, policies, seen, warnings),
            _mask_expr(expr.low, snapshot, tables, policies, seen, warnings),
            _mask_expr(expr.high, snapshot, tables, policies, seen, warnings),
            expr.negated,
        )
    if isinstance(expr, IsNull):
        return IsNull(
            _mask_expr(expr.value, snapshot, tables, policies, seen, warnings),
            expr.negated,
        )
    if isinstance(expr, Like):
        return Like(
            _mask_expr(expr.value, snapshot, tables, policies, seen, warnings),
            _mask_expr(expr.pattern, snapshot, tables, policies, seen, warnings),
            expr.negated,
        )
    if isinstance(expr, Case):
        return Case(
            tuple(
                (
                    _mask_expr(condition, snapshot, tables, policies, seen, warnings),
                    _mask_expr(result, snapshot, tables, policies, seen, warnings),
                )
                for condition, result in expr.conditions
            ),
            (
                _mask_expr(expr.default, snapshot, tables, policies, seen, warnings)
                if expr.default is not None
                else None
            ),
        )
    if isinstance(expr, Cast):
        return Cast(
            _mask_expr(expr.value, snapshot, tables, policies, seen, warnings),
            expr.type_name,
        )
    if isinstance(expr, TupleExpr):
        return TupleExpr(
            tuple(
                _mask_expr(item, snapshot, tables, policies, seen, warnings) for item in expr.items
            )
        )
    # Subquery expressions are traversed as whole queries elsewhere.
    return expr


def _resolve_mask(
    expr: ColumnRef, snapshot: Snapshot, tables: dict[str, str]
) -> tuple[str, str, str, str | None] | None:
    if len(expr.parts) == 2:
        table_name = tables.get(expr.parts[0])
        if table_name is None:
            return None
        mask = snapshot.column_mask(table_name, expr.name)
        if mask is None:
            return None
        return table_name, expr.name, mask.pii_level, mask.mask_rule
    matches = [
        (table_name, expr.name, snapshot.column_mask(table_name, expr.name))
        for table_name in set(tables.values())
        if snapshot.column_mask(table_name, expr.name) is not None
    ]
    unique = {
        (name, mask.column_name, mask.pii_level, mask.mask_rule)
        for name, _, mask in matches
        if mask
    }
    if len(unique) != 1:
        return None
    table_name, column_name, pii_level, mask_rule = next(iter(unique))
    return table_name, column_name, pii_level, mask_rule


def _rewrite_filters(
    query: Query,
    snapshot: Snapshot,
    *,
    principal: GuardPrincipal,
    inherited_ctes: set[str],
    policies: list[AppliedPolicy],
) -> None:
    ctes = inherited_ctes | {item.name for item in query.ctes}
    tables = _local_tables(query, ctes)
    predicates: list[Expr] = []
    for qualifier, table_name in tables.items():
        policy = snapshot.row_filter(table_name)
        if policy is None:
            continue
        predicates.append(
            BinaryOp(
                "=",
                ColumnRef(parts=(qualifier, policy.column)),
                Parameter(principal.tenant_id),
            )
        )
        policies.append(
            AppliedPolicy(
                "row_filter",
                {
                    "table": table_name,
                    "column": policy.column,
                    "bound": True,
                },
            )
        )
    if predicates:
        predicate = predicates[0]
        for extra in predicates[1:]:
            predicate = BinaryOp("AND", predicate, extra)
        query.where = predicate if query.where is None else BinaryOp("AND", query.where, predicate)

    for cte in query.ctes:
        _rewrite_filters(
            cte.query,
            snapshot,
            principal=principal,
            inherited_ctes=inherited_ctes,
            policies=policies,
        )
    for source in _sources(query):
        if isinstance(source, SubquerySource):
            _rewrite_filters(
                source.query,
                snapshot,
                principal=principal,
                inherited_ctes=ctes,
                policies=policies,
            )
    for expr in _expression_slots(query):
        for subquery in _expr_queries(expr):
            _rewrite_filters(
                subquery,
                snapshot,
                principal=principal,
                inherited_ctes=ctes,
                policies=policies,
            )
    for part in query.unions:
        _rewrite_filters(
            part.query,
            snapshot,
            principal=principal,
            inherited_ctes=ctes,
            policies=policies,
        )


def _local_tables(query: Query, ctes: set[str]) -> dict[str, str]:
    tables: dict[str, str] = {}
    for source in _sources(query):
        if not isinstance(source, TableSource) or source.name in ctes:
            continue
        tables[source.alias or source.name] = source.name
    return tables


def _sources(query: Query) -> list[Source]:
    values: list[Source] = []
    if query.from_ is not None:
        values.append(query.from_)
    values.extend(join.source for join in query.joins)
    return values


def _expression_slots(query: Query) -> list[Expr]:
    values: list[Expr] = [item.expr for item in query.columns]
    values.extend(join.on for join in query.joins if join.on is not None)
    if query.where is not None:
        values.append(query.where)
    values.extend(query.group_by)
    if query.having is not None:
        values.append(query.having)
    values.extend(item.expr for item in query.order_by)
    return values


def _expr_queries(expr: Expr) -> list[Query]:
    if isinstance(expr, InSubquery):
        return [expr.query]
    if isinstance(expr, SubqueryExpr):
        return [expr.query]
    if isinstance(expr, Exists):
        return [expr.query]
    if isinstance(expr, Function):
        return [item for arg in expr.args for item in _expr_queries(arg)]
    if isinstance(expr, BinaryOp):
        return [*_expr_queries(expr.left), *_expr_queries(expr.right)]
    if isinstance(expr, UnaryOp):
        return _expr_queries(expr.operand)
    if isinstance(expr, InExpr):
        return [item for value in (expr.value, *expr.items) for item in _expr_queries(value)]
    if isinstance(expr, Between):
        return [
            item for value in (expr.value, expr.low, expr.high) for item in _expr_queries(value)
        ]
    if isinstance(expr, IsNull):
        return _expr_queries(expr.value)
    if isinstance(expr, Like):
        return [*_expr_queries(expr.value), *_expr_queries(expr.pattern)]
    if isinstance(expr, Case):
        return [
            item
            for condition, result in expr.conditions
            for value in (condition, result)
            for item in _expr_queries(value)
        ] + (list(_expr_queries(expr.default)) if expr.default else [])
    if isinstance(expr, Cast):
        return _expr_queries(expr.value)
    if isinstance(expr, TupleExpr):
        return [item for value in expr.items for item in _expr_queries(value)]
    return []
