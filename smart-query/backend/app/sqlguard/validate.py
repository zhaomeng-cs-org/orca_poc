"""Layer 1: static validation over the dialect-neutral IR."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.errors import SqlPermissionError, SqlValidationError
from app.sqlguard.ir import (
    Between,
    BinaryOp,
    Case,
    Cast,
    ColumnRef,
    Exists,
    Expr,
    Extract,
    Function,
    InExpr,
    InSubquery,
    IntervalExpr,
    IsNull,
    Like,
    Literal,
    Parameter,
    Query,
    SelectItem,
    Source,
    Star,
    SubqueryExpr,
    SubquerySource,
    TableSource,
    TupleExpr,
    UnaryOp,
    query_sources,
)
from app.sqlguard.snapshot import Snapshot

_INTERVAL_UNITS = frozenset(
    {"year", "quarter", "month", "week", "day", "hour", "minute", "second", "microsecond"}
)

AGGREGATE_FUNCTIONS = frozenset(
    {
        "any_value",
        "approx_count_distinct",
        "array_agg",
        "avg",
        "bit_and",
        "bit_or",
        "bool_and",
        "bool_or",
        "corr",
        "count",
        "covar_pop",
        "covar_samp",
        "every",
        "group_concat",
        "max",
        "median",
        "min",
        "percentile_cont",
        "percentile_disc",
        "stddev",
        "stddev_pop",
        "stddev_samp",
        "string_agg",
        "sum",
        "var_pop",
        "var_samp",
        "variance",
    }
)

SCALAR_FUNCTIONS = frozenset(
    {
        "abs",
        "add_months",
        "ceil",
        "ceiling",
        "char_length",
        "character_length",
        "coalesce",
        "concat",
        "concat_ws",
        "current_date",
        "current_timestamp",
        "date",
        "date_add",
        "date_format",
        "date_sub",
        "date_trunc",
        "datediff",
        "day",
        "dayofweek",
        "dayofyear",
        "exp",
        "extract",
        "floor",
        "from_base64",
        "from_unixtime",
        "greatest",
        "hour",
        "if",
        "ifnull",
        "initcap",
        "isnull",
        "last_day",
        "lcase",
        "least",
        "left",
        "length",
        "ln",
        "locate",
        "log",
        "log10",
        "lower",
        "lpad",
        "ltrim",
        "md5",
        "minute",
        "mod",
        "month",
        "months_between",
        "now",
        "nullif",
        "power",
        "quarter",
        "regexp_extract",
        "regexp_like",
        "regexp_replace",
        "repeat",
        "replace",
        "reverse",
        "right",
        "round",
        "rpad",
        "rtrim",
        "second",
        "sha1",
        "sha2",
        "sign",
        "split_part",
        "sqrt",
        "strpos",
        "substr",
        "substring",
        "to_base64",
        "to_char",
        "to_date",
        "to_timestamp",
        "trim",
        "trunc",
        "ucase",
        "unix_timestamp",
        "upper",
        "uuid",
        "weekofyear",
        "year",
    }
)

DENIED_FUNCTIONS = frozenset(
    {
        "benchmark",
        "broker",
        "copy_from",
        "copy_to",
        "curl",
        "dblink",
        "dblink_connect",
        "dblink_exec",
        "exec",
        "export",
        "file",
        "get_lock",
        "hdfs",
        "jdbc",
        "load",
        "load_file",
        "lo_export",
        "lo_import",
        "mysql",
        "odbc",
        "pg_cancel_backend",
        "pg_ls_dir",
        "pg_read_binary_file",
        "pg_read_file",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_write_file",
        "query_to_xml",
        "release_lock",
        "s3",
        "set_config",
        "sleep",
        "sys_eval",
        "sys_exec",
        "system",
    }
)

ALLOWED_FUNCTIONS = AGGREGATE_FUNCTIONS | SCALAR_FUNCTIONS


@dataclass(slots=True)
class SourceBinding:
    qualifier: str
    table_name: str | None
    columns: tuple[str, ...]
    is_table: bool = False


@dataclass(slots=True)
class Scope:
    bindings: list[SourceBinding] = field(default_factory=list)
    parent: Scope | None = None

    def binding(self, qualifier: str) -> SourceBinding | None:
        for item in self.bindings:
            if item.qualifier == qualifier:
                return item
        if self.parent is not None:
            return self.parent.binding(qualifier)
        return None

    def matching(self, column: str) -> list[SourceBinding]:
        matches = [item for item in self.bindings if column in item.columns]
        if matches:
            return matches
        if self.parent is not None:
            return self.parent.matching(column)
        return []


def validate_query(
    query: Query,
    snapshot: Snapshot,
    *,
    warnings: list[str] | None = None,
    allow_parameters: bool = False,
) -> tuple[str, ...]:
    """Validate ``query`` in place (expanding stars) and return output columns."""
    sink = warnings if warnings is not None else []
    ctes: dict[str, tuple[str, ...]] = {}
    return _validate_query(
        query,
        snapshot,
        ctes=ctes,
        outer=None,
        warnings=sink,
        allow_parameters=allow_parameters,
    )


def _validate_query(
    query: Query,
    snapshot: Snapshot,
    *,
    ctes: dict[str, tuple[str, ...]],
    outer: Scope | None,
    warnings: list[str],
    allow_parameters: bool,
) -> tuple[str, ...]:
    local_ctes = dict(ctes)
    for cte in query.ctes:
        output = _validate_query(
            cte.query,
            snapshot,
            ctes=local_ctes,
            outer=None,
            warnings=warnings,
            allow_parameters=allow_parameters,
        )
        if cte.columns:
            if len(cte.columns) != len(output):
                _validation("cte_columns", cte.name, "CTE column list does not match query")
            output = cte.columns
        _ensure_unique(output, "cte_columns", cte.name)
        local_ctes[cte.name] = output

    scope = Scope(parent=outer)
    for source in query_sources(query):
        scope.bindings.append(
            _bind_source(source, snapshot, local_ctes, warnings, allow_parameters)
        )
    _ensure_unique_qualifiers(scope)

    expanded: list[SelectItem] = []
    for item in query.columns:
        if isinstance(item.expr, Star):
            expanded.extend(_expand_star(item.expr, scope, warnings))
        else:
            expanded.append(item)
    if not expanded:
        _validation("select_shape", "columns", "SELECT must produce at least one column")
    query.columns = expanded

    aliases = {item.alias for item in query.columns if item.alias}
    for item in query.columns:
        _validate_expr(item.expr, scope, snapshot, local_ctes, aliases, allow_parameters)
    for join in query.joins:
        if join.on is not None:
            _validate_expr(join.on, scope, snapshot, local_ctes, aliases, allow_parameters)
    if query.where is not None:
        _validate_expr(query.where, scope, snapshot, local_ctes, set(), allow_parameters)
    for expr in query.group_by:
        _validate_expr(expr, scope, snapshot, local_ctes, aliases, allow_parameters)
    if query.having is not None:
        _validate_expr(query.having, scope, snapshot, local_ctes, aliases, allow_parameters)
    for order_item in query.order_by:
        _validate_expr(order_item.expr, scope, snapshot, local_ctes, aliases, allow_parameters)

    if query.limit is not None and query.limit <= 0:
        _validation("limit", "LIMIT", "LIMIT must be a positive integer")
    if query.offset is not None and query.offset < 0:
        _validation("offset", "OFFSET", "OFFSET must not be negative")

    for part in query.unions:
        _validate_query(
            part.query,
            snapshot,
            ctes=local_ctes,
            outer=outer,
            warnings=warnings,
            allow_parameters=allow_parameters,
        )

    output = tuple(_output_name(item) for item in query.columns)
    _ensure_unique(output, "duplicate_output", "SELECT")
    return output


def _bind_source(
    source: Source,
    snapshot: Snapshot,
    ctes: dict[str, tuple[str, ...]],
    warnings: list[str],
    allow_parameters: bool,
) -> SourceBinding:
    if isinstance(source, TableSource):
        if source.schema:
            raise SqlPermissionError(
                "Cross-schema or cross-database reference is not allowed",
                details={
                    "rule": "cross_schema",
                    "location": f"{source.schema}.{source.name}",
                },
            )
        qualifier = source.alias or source.name
        if source.name in ctes:
            return SourceBinding(qualifier=qualifier, table_name=None, columns=ctes[source.name])
        if not snapshot.visible(source.name):
            raise SqlPermissionError(
                f"Table {source.name!r} is not available in the release snapshot",
                details={"rule": "table_not_allowed", "location": source.name},
            )
        return SourceBinding(
            qualifier=qualifier,
            table_name=source.name,
            columns=tuple(column.column_name for column in snapshot.columns(source.name)),
            is_table=True,
        )
    if isinstance(source, SubquerySource):
        output = _validate_query(
            source.query,
            snapshot,
            ctes=ctes,
            outer=None,
            warnings=warnings,
            allow_parameters=allow_parameters,
        )
        return SourceBinding(
            qualifier=source.alias or "",
            table_name=None,
            columns=output,
        )
    raise AssertionError("unreachable source")


def _ensure_unique_qualifiers(scope: Scope) -> None:
    seen: set[str] = set()
    for binding in scope.bindings:
        if not binding.qualifier:
            continue
        if binding.qualifier in seen:
            _validation(
                "ambiguous_alias",
                binding.qualifier,
                f"duplicate table alias {binding.qualifier!r}",
            )
        seen.add(binding.qualifier)


def _expand_star(star: Star, scope: Scope, warnings: list[str]) -> list[SelectItem]:
    if star.qualifier:
        binding = scope.binding(star.qualifier)
        if binding is None:
            raise SqlPermissionError(
                f"Table alias {star.qualifier!r} is not in scope",
                details={"rule": "unknown_table", "location": star.qualifier},
            )
        targets = [binding]
    else:
        targets = scope.bindings
    if not targets:
        _validation("select_shape", "*", "SELECT * requires a FROM source")
    expanded: list[SelectItem] = []
    used_names: set[str] = set()
    for binding in targets:
        if not binding.columns:
            _validation("unknown_column", "*", "source has no visible columns")
        for name in binding.columns:
            parts = (binding.qualifier, name) if binding.qualifier else (name,)
            alias = None
            if name in used_names:
                # Keep the expanded result set unambiguous for clients/charts.
                alias = f"{binding.qualifier}_{name}" if binding.qualifier else name
                suffix = 2
                while alias in used_names:
                    alias = f"{alias}_{suffix}"
                    suffix += 1
            used_names.add(alias or name)
            expanded.append(SelectItem(expr=ColumnRef(parts=parts), alias=alias))
    table_names = ", ".join(item.qualifier for item in targets)
    warnings.append(f"select * expanded to {len(expanded)} visible column(s) for {table_names}")
    return expanded


def _validate_expr(
    expr: Expr,
    scope: Scope,
    snapshot: Snapshot,
    ctes: dict[str, tuple[str, ...]],
    aliases: set[str],
    allow_parameters: bool,
) -> None:
    if isinstance(expr, ColumnRef):
        _validate_column(expr, scope, aliases)
        return
    if isinstance(expr, Literal):
        return
    if isinstance(expr, Star):
        _validation("star", "*", "star is only allowed as a whole select item")
    if isinstance(expr, Parameter):
        if not allow_parameters:
            _validation("parameter", "parameter", "SQL parameters are not allowed")
        return
    if isinstance(expr, Function):
        lowered = expr.name.lower()
        if lowered in DENIED_FUNCTIONS:
            raise SqlPermissionError(
                f"Function {expr.name!r} is forbidden",
                details={"rule": "denied_function", "location": expr.name},
            )
        if lowered not in ALLOWED_FUNCTIONS:
            raise SqlPermissionError(
                f"Function {expr.name!r} is not allowlisted",
                details={"rule": "function_not_allowed", "location": expr.name},
            )
        for arg in expr.args:
            _validate_expr(arg, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, BinaryOp):
        _validate_expr(expr.left, scope, snapshot, ctes, aliases, allow_parameters)
        _validate_expr(expr.right, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, UnaryOp):
        _validate_expr(expr.operand, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, InExpr):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        for item in expr.items:
            _validate_expr(item, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, InSubquery):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        _validate_query(
            expr.query,
            snapshot,
            ctes=ctes,
            outer=scope,
            warnings=[],
            allow_parameters=allow_parameters,
        )
        return
    if isinstance(expr, Between):
        for item in (expr.value, expr.low, expr.high):
            _validate_expr(item, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, IsNull):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, Like):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        _validate_expr(expr.pattern, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, Case):
        for condition, result in expr.conditions:
            _validate_expr(condition, scope, snapshot, ctes, aliases, allow_parameters)
            _validate_expr(result, scope, snapshot, ctes, aliases, allow_parameters)
        if expr.default is not None:
            _validate_expr(expr.default, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, Cast):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, Extract):
        _validate_expr(expr.value, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, IntervalExpr):
        _validate_expr(expr.quantity, scope, snapshot, ctes, aliases, allow_parameters)
        if expr.unit.lower() not in _INTERVAL_UNITS:
            _validation("interval_unit", expr.unit, f"unsupported interval unit {expr.unit!r}")
        return
    if isinstance(expr, TupleExpr):
        for item in expr.items:
            _validate_expr(item, scope, snapshot, ctes, aliases, allow_parameters)
        return
    if isinstance(expr, SubqueryExpr):
        _validate_query(
            expr.query,
            snapshot,
            ctes=ctes,
            outer=scope,
            warnings=[],
            allow_parameters=allow_parameters,
        )
        return
    if isinstance(expr, Exists):
        _validate_query(
            expr.query,
            snapshot,
            ctes=ctes,
            outer=scope,
            warnings=[],
            allow_parameters=allow_parameters,
        )
        return
    raise AssertionError(f"unhandled IR expression {type(expr).__name__}")


def _validate_column(expr: ColumnRef, scope: Scope, aliases: set[str]) -> None:
    if len(expr.parts) == 1:
        name = expr.name
        bindings = scope.matching(name)
        if bindings:
            return
        if name in aliases:
            return
        raise SqlPermissionError(
            f"Column {name!r} is not available in the release snapshot",
            details={"rule": "column_not_allowed", "location": name},
        )
    qualifier, name = expr.parts[-2], expr.parts[-1]
    binding = scope.binding(qualifier)
    if binding is None:
        raise SqlPermissionError(
            f"Table or alias {qualifier!r} is not in scope",
            details={"rule": "unknown_table", "location": qualifier},
        )
    if name not in binding.columns:
        raise SqlPermissionError(
            f"Column {qualifier}.{name} is not available in the release snapshot",
            details={"rule": "column_not_allowed", "location": f"{qualifier}.{name}"},
        )


def _output_name(item: SelectItem) -> str:
    if item.alias:
        return item.alias
    expr = item.expr
    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, Function):
        return expr.name
    if isinstance(expr, Extract):
        return "extract"
    if isinstance(expr, Cast):
        return _output_name(SelectItem(expr=expr.value))
    return "?column?"


def _ensure_unique(values: tuple[str, ...], rule: str, location: str) -> None:
    if len(set(values)) != len(values):
        _validation(rule, location, "duplicate column names are not allowed")


def _validation(rule: str, location: str, message: str) -> None:
    raise SqlValidationError(
        message,
        details={"rule": rule, "location": location},
    )
