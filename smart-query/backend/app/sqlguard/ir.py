"""Dialect-neutral relational IR and its SQL writer.

Both parsers produce exactly these nodes.  Validation and rewriting operate on
this tree; the PG/Doris adapters only translate their parser output into the IR
and render the final IR back through their serializer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from typing import Literal as TypingLiteral

Dialect = TypingLiteral["pg", "doris"]


@dataclass(slots=True)
class Literal:
    value: Any
    kind: TypingLiteral["number", "string", "bool", "null"] = "string"


@dataclass(slots=True)
class ColumnRef:
    parts: tuple[str, ...]

    @property
    def qualifier(self) -> str | None:
        return self.parts[-2] if len(self.parts) >= 2 else None

    @property
    def name(self) -> str:
        return self.parts[-1]


@dataclass(slots=True)
class Star:
    qualifier: str | None = None


@dataclass(slots=True)
class Parameter:
    value: Any


@dataclass(slots=True)
class Function:
    name: str
    args: tuple[Expr, ...] = ()
    distinct: bool = False
    star: bool = False


@dataclass(slots=True)
class BinaryOp:
    op: str
    left: Expr
    right: Expr


@dataclass(slots=True)
class UnaryOp:
    op: str
    operand: Expr


@dataclass(slots=True)
class InExpr:
    value: Expr
    items: tuple[Expr, ...]
    negated: bool = False


@dataclass(slots=True)
class InSubquery:
    value: Expr
    query: Query
    negated: bool = False


@dataclass(slots=True)
class Between:
    value: Expr
    low: Expr
    high: Expr
    negated: bool = False


@dataclass(slots=True)
class IsNull:
    value: Expr
    negated: bool = False


@dataclass(slots=True)
class Like:
    value: Expr
    pattern: Expr
    negated: bool = False


@dataclass(slots=True)
class Case:
    conditions: tuple[tuple[Expr, Expr], ...]
    default: Expr | None = None


@dataclass(slots=True)
class Cast:
    value: Expr
    type_name: str


@dataclass(slots=True)
class Extract:
    part: str
    value: Expr


@dataclass(slots=True)
class TupleExpr:
    items: tuple[Expr, ...]


@dataclass(slots=True)
class SubqueryExpr:
    query: Query


@dataclass(slots=True)
class Exists:
    query: Query
    negated: bool = False


@dataclass(slots=True)
class IntervalExpr:
    """INTERVAL <quantity> <unit> argument for date arithmetic (Doris only)."""

    quantity: Expr
    unit: str


Expr = (
    Literal
    | ColumnRef
    | Star
    | Parameter
    | Function
    | BinaryOp
    | UnaryOp
    | InExpr
    | InSubquery
    | Between
    | IsNull
    | Like
    | Case
    | Cast
    | Extract
    | TupleExpr
    | SubqueryExpr
    | Exists
    | IntervalExpr
)


@dataclass(slots=True)
class TableSource:
    name: str
    schema: str | None = None
    alias: str | None = None


@dataclass(slots=True)
class SubquerySource:
    query: Query
    alias: str | None = None


Source = TableSource | SubquerySource


@dataclass(slots=True)
class Join:
    kind: str
    source: Source
    on: Expr | None = None
    using: tuple[str, ...] = ()


@dataclass(slots=True)
class OrderItem:
    expr: Expr
    desc: bool = False
    nulls: TypingLiteral["first", "last"] | None = None


@dataclass(slots=True)
class SelectItem:
    expr: Expr
    alias: str | None = None


@dataclass(slots=True)
class CTE:
    name: str
    query: Query
    columns: tuple[str, ...] = ()


@dataclass(slots=True)
class UnionPart:
    query: Query
    all: bool = True


@dataclass(slots=True)
class Query:
    columns: list[SelectItem] = field(default_factory=list)
    from_: Source | None = None
    joins: list[Join] = field(default_factory=list)
    where: Expr | None = None
    group_by: list[Expr] = field(default_factory=list)
    having: Expr | None = None
    order_by: list[OrderItem] = field(default_factory=list)
    limit: int | None = None
    offset: int | None = None
    ctes: list[CTE] = field(default_factory=list)
    unions: list[UnionPart] = field(default_factory=list)
    distinct: bool = False


class SqlGuardParseError(Exception):
    """Internal parser failure carrying the Layer-1 rule that rejected it."""

    def __init__(self, rule: str, message: str, location: str = "statement") -> None:
        self.rule = rule
        self.message = message
        self.location = location
        super().__init__(message)


# EXTRACT is rendered as a keyword (not a quoted identifier), so the part must
# come from a fixed vocabulary rather than arbitrary parser text.
EXTRACT_PARTS = frozenset(
    {
        "century",
        "day",
        "dayofweek",
        "dayofyear",
        "decade",
        "dow",
        "doy",
        "epoch",
        "hour",
        "isodow",
        "isoyear",
        "microsecond",
        "microseconds",
        "millennium",
        "millisecond",
        "milliseconds",
        "minute",
        "month",
        "quarter",
        "second",
        "timezone",
        "timezone_hour",
        "timezone_minute",
        "week",
        "year",
    }
)


def extract_part(value: str) -> str:
    part = value.strip().strip("'\"").lower()
    if part not in EXTRACT_PARTS:
        raise SqlGuardParseError("extract_part", f"EXTRACT part {value!r} is not allowed")
    return part


def table_source_name(source: Source) -> str | None:
    return source.name if isinstance(source, TableSource) else None


def query_sources(query: Query) -> list[Source]:
    """Return every FROM/JOIN source in textual order."""
    sources: list[Source] = []
    if query.from_ is not None:
        sources.append(query.from_)
    sources.extend(join.source for join in query.joins)
    return sources


def iter_subqueries(query: Query) -> list[Query]:
    """Yield nested queries (CTEs, FROM subqueries, expression subqueries)."""
    found: list[Query] = []
    for cte in query.ctes:
        found.append(cte.query)
        found.extend(iter_subqueries(cte.query))
    for source in query_sources(query):
        if isinstance(source, SubquerySource):
            found.append(source.query)
            found.extend(iter_subqueries(source.query))
    for expr in _query_expressions(query):
        for subquery in _expr_subqueries(expr):
            found.append(subquery)
            found.extend(iter_subqueries(subquery))
    for part in query.unions:
        found.append(part.query)
        found.extend(iter_subqueries(part.query))
    return found


def _query_expressions(query: Query) -> list[Expr]:
    values: list[Expr] = [item.expr for item in query.columns]
    for join in query.joins:
        if join.on is not None:
            values.append(join.on)
    values.extend(query.group_by)
    values.extend(item.expr for item in query.order_by)
    if query.where is not None:
        values.append(query.where)
    if query.having is not None:
        values.append(query.having)
    return values


def _expr_subqueries(expr: Expr) -> list[Query]:
    if isinstance(expr, (InSubquery, SubqueryExpr)):
        return [expr.query]
    if isinstance(expr, Exists):
        return [expr.query]
    if isinstance(expr, Function):
        return [sub for arg in expr.args for sub in _expr_subqueries(arg)]
    if isinstance(expr, BinaryOp):
        return [*_expr_subqueries(expr.left), *_expr_subqueries(expr.right)]
    if isinstance(expr, UnaryOp):
        return _expr_subqueries(expr.operand)
    if isinstance(expr, InExpr):
        return [sub for item in (expr.value, *expr.items) for sub in _expr_subqueries(item)]
    if isinstance(expr, Between):
        return [sub for item in (expr.value, expr.low, expr.high) for sub in _expr_subqueries(item)]
    if isinstance(expr, IsNull):
        return _expr_subqueries(expr.value)
    if isinstance(expr, Like):
        return [*_expr_subqueries(expr.value), *_expr_subqueries(expr.pattern)]
    if isinstance(expr, Case):
        return [
            sub
            for condition, result in expr.conditions
            for item in (condition, result)
            for sub in _expr_subqueries(item)
        ] + (list(_expr_subqueries(expr.default)) if expr.default else [])
    if isinstance(expr, Cast):
        return _expr_subqueries(expr.value)
    if isinstance(expr, Extract):
        return _expr_subqueries(expr.value)
    if isinstance(expr, TupleExpr):
        return [sub for item in expr.items for sub in _expr_subqueries(item)]
    return []


def quote_identifier(name: str, dialect: Dialect) -> str:
    if dialect == "pg":
        return '"' + name.replace('"', '""') + '"'
    return "`" + name.replace("`", "``") + "`"


def _quote_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class _Renderer:
    def __init__(self, dialect: Dialect) -> None:
        self.dialect = dialect
        self.params: list[Any] = []

    def ident(self, name: str) -> str:
        return quote_identifier(name, self.dialect)

    def placeholder(self, value: Any) -> str:
        self.params.append(value)
        if self.dialect == "pg":
            return f"${len(self.params)}"
        # Doris keeps '?' in the IR/writeback so sqlglot can re-parse it; the
        # Doris adapter converts positional '?' placeholders to aiomysql
        # pyformat %s at the driver boundary (see app/datasources/doris.py).
        return "?"

    def query(self, query: Query, *, include_with: bool = True) -> str:
        prefix = ""
        if include_with and query.ctes:
            ctes = ", ".join(self.cte(item) for item in query.ctes)
            prefix = f"WITH {ctes} "
        core = self.select_core(query)
        for part in query.unions:
            operator = "UNION ALL" if part.all else "UNION"
            core = f"{core} {operator} {self.query(part.query)}"
        if query.order_by:
            order = ", ".join(self.order_item(item) for item in query.order_by)
            core = f"{core} ORDER BY {order}"
        if query.limit is not None:
            core = f"{core} LIMIT {query.limit}"
        elif query.offset is not None and self.dialect == "doris":
            # Doris accepts a bare OFFSET; keep it explicit for round-trips.
            core = f"{core} LIMIT 18446744073709551615"
        if query.offset is not None:
            core = f"{core} OFFSET {query.offset}"
        return prefix + core

    def cte(self, cte: CTE) -> str:
        columns = ""
        if cte.columns:
            columns = "(" + ", ".join(self.ident(name) for name in cte.columns) + ")"
        return f"{self.ident(cte.name)}{columns} AS ({self.query(cte.query)})"

    def select_core(self, query: Query) -> str:
        distinct = " DISTINCT" if query.distinct else ""
        columns = ", ".join(self.select_item(item) for item in query.columns)
        sql = f"SELECT{distinct} {columns}"
        if query.from_ is not None:
            sql += f" FROM {self.source(query.from_)}"
        for join in query.joins:
            sql += f" {self.join(join)}"
        if query.where is not None:
            sql += f" WHERE {self.expr(query.where)}"
        if query.group_by:
            sql += " GROUP BY " + ", ".join(self.expr(item) for item in query.group_by)
        if query.having is not None:
            sql += f" HAVING {self.expr(query.having)}"
        return sql

    def source(self, source: Source) -> str:
        if isinstance(source, TableSource):
            name = self.ident(source.name)
            if source.schema:
                name = f"{self.ident(source.schema)}.{name}"
            if source.alias:
                name += f" AS {self.ident(source.alias)}"
            return name
        text = f"({self.query(source.query)})"
        if source.alias:
            text += f" AS {self.ident(source.alias)}"
        return text

    def join(self, join: Join) -> str:
        kind = join.kind.upper()
        if kind == "INNER":
            text = f"JOIN {self.source(join.source)}"
        elif kind == "CROSS":
            text = f"CROSS JOIN {self.source(join.source)}"
        else:
            text = f"{kind} JOIN {self.source(join.source)}"
        if join.on is not None:
            text += f" ON {self.expr(join.on)}"
        elif join.using:
            text += " USING (" + ", ".join(self.ident(name) for name in join.using) + ")"
        return text

    def select_item(self, item: SelectItem) -> str:
        text = self.expr(item.expr)
        if item.alias:
            text += f" AS {self.ident(item.alias)}"
        return text

    def order_item(self, item: OrderItem) -> str:
        text = self.expr(item.expr)
        text += " DESC" if item.desc else " ASC"
        if item.nulls:
            text += f" NULLS {item.nulls.upper()}"
        return text

    def expr(self, expr: Expr) -> str:
        if isinstance(expr, Literal):
            if expr.kind == "null":
                return "NULL"
            if expr.kind == "bool":
                return "TRUE" if expr.value else "FALSE"
            if expr.kind == "number":
                return str(expr.value)
            return _quote_string(str(expr.value))
        if isinstance(expr, ColumnRef):
            return ".".join(self.ident(part) for part in expr.parts)
        if isinstance(expr, Star):
            if expr.qualifier:
                return f"{self.ident(expr.qualifier)}.*"
            return "*"
        if isinstance(expr, Parameter):
            return self.placeholder(expr.value)
        if isinstance(expr, IntervalExpr):
            return f"INTERVAL {self.expr(expr.quantity)} {expr.unit}"
        if isinstance(expr, Function):
            name = expr.name
            if expr.star:
                args = "*"
            elif expr.distinct:
                args = "DISTINCT " + ", ".join(self.expr(arg) for arg in expr.args)
            else:
                args = ", ".join(self.expr(arg) for arg in expr.args)
            return f"{name}({args})"
        if isinstance(expr, BinaryOp):
            return f"({self.expr(expr.left)} {expr.op} {self.expr(expr.right)})"
        if isinstance(expr, UnaryOp):
            if expr.op.upper() == "NOT":
                return f"(NOT {self.expr(expr.operand)})"
            return f"({expr.op}{self.expr(expr.operand)})"
        if isinstance(expr, InExpr):
            operator = "NOT IN" if expr.negated else "IN"
            items = ", ".join(self.expr(item) for item in expr.items)
            return f"({self.expr(expr.value)} {operator} ({items}))"
        if isinstance(expr, InSubquery):
            operator = "NOT IN" if expr.negated else "IN"
            return f"({self.expr(expr.value)} {operator} ({self.query(expr.query)}))"
        if isinstance(expr, Between):
            operator = "NOT BETWEEN" if expr.negated else "BETWEEN"
            return (
                f"({self.expr(expr.value)} {operator} {self.expr(expr.low)} "
                f"AND {self.expr(expr.high)})"
            )
        if isinstance(expr, IsNull):
            operator = "IS NOT NULL" if expr.negated else "IS NULL"
            return f"({self.expr(expr.value)} {operator})"
        if isinstance(expr, Like):
            operator = "NOT LIKE" if expr.negated else "LIKE"
            return f"({self.expr(expr.value)} {operator} {self.expr(expr.pattern)})"
        if isinstance(expr, Case):
            parts = ["CASE"]
            for condition, result in expr.conditions:
                parts.append(f"WHEN {self.expr(condition)} THEN {self.expr(result)}")
            if expr.default is not None:
                parts.append(f"ELSE {self.expr(expr.default)}")
            parts.append("END")
            return " ".join(parts)
        if isinstance(expr, Cast):
            return f"CAST({self.expr(expr.value)} AS {expr.type_name})"
        if isinstance(expr, Extract):
            return f"EXTRACT({expr.part.upper()} FROM {self.expr(expr.value)})"
        if isinstance(expr, TupleExpr):
            return "(" + ", ".join(self.expr(item) for item in expr.items) + ")"
        if isinstance(expr, SubqueryExpr):
            return f"({self.query(expr.query)})"
        if isinstance(expr, Exists):
            prefix = "NOT EXISTS" if expr.negated else "EXISTS"
            return f"{prefix} ({self.query(expr.query)})"
        raise TypeError(f"unsupported IR expression: {type(expr).__name__}")


def render_query(query: Query, dialect: Dialect) -> tuple[str, list[Any]]:
    renderer = _Renderer(dialect)
    sql = renderer.query(query)
    return sql, renderer.params


def sql_snippet(sql: str, limit: int = 160) -> str:
    compact = " ".join(sql.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"
