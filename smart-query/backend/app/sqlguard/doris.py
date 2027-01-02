"""Doris parser/serializer adapter built on sqlglot."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from typing import Literal as TypingLiteral

import sqlglot
from sqlglot import exp

from app.sqlguard.ir import (
    CTE,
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
    Join,
    Like,
    Literal,
    OrderItem,
    Parameter,
    Query,
    SelectItem,
    Source,
    SqlGuardParseError,
    Star,
    SubqueryExpr,
    SubquerySource,
    TableSource,
    TupleExpr,
    UnaryOp,
    UnionPart,
    extract_part,
    render_query,
)

_COMPARISON_CLASSES: tuple[tuple[type[exp.Expression], str], ...] = (
    (exp.EQ, "="),
    (exp.NEQ, "<>"),
    (exp.GT, ">"),
    (exp.GTE, ">="),
    (exp.LT, "<"),
    (exp.LTE, "<="),
)
_ARITHMETIC_CLASSES: tuple[tuple[type[exp.Expression], str], ...] = (
    (exp.Add, "+"),
    (exp.Sub, "-"),
    (exp.Mul, "*"),
    (exp.Div, "/"),
    (exp.Mod, "%"),
    (exp.DPipe, "||"),
)
_ALLOWED_TYPES = re.compile(r"^[A-Za-z][A-Za-z0-9_ ]*(\([0-9, ]+\))?$")


_INTERVAL_UNITS = frozenset(
    {"year", "quarter", "month", "week", "day", "hour", "minute", "second", "microsecond"}
)

_CURRENT_DATE_KEYWORDS = {
    "current_date": "current_date",
    "curdate": "current_date",
    "current_timestamp": "current_timestamp",
    "curtime": "current_timestamp",
}



def _unwrap_temporal(node: exp.Expression) -> exp.Expression:
    """Strip sqlglot's implicit date/datetime coercion wrappers."""
    if isinstance(node, (exp.TsOrDsToDate, exp.TsOrDsToTimestamp)):
        return cast(exp.Expression, node.this)
    return node


def _interval_unit_name(node: exp.Expression | None) -> str:
    if node is None:
        raise SqlGuardParseError("expression", "missing interval unit")
    name = str(getattr(node, "name", None) or node).upper()
    if name.lower() not in _INTERVAL_UNITS:
        raise SqlGuardParseError("expression", f"unsupported interval unit {name!r}")
    return name


def _current_date_function_name(node: exp.Column) -> str | None:
    """Return the canonical scalar-function name for a CURRENT_DATE-like column.

    sqlglot parses bare ``CURRENT_DATE`` as an unquoted Column rather than a
    function; treat the reserved keyword as a whitelisted scalar function so
    it is never mistaken for a column reference.
    """
    if node.db or node.catalog or node.table:
        return None
    ident = node.this
    if getattr(ident, "quoted", False):
        return None
    name = str(getattr(node, "name", "")).lower()
    return _CURRENT_DATE_KEYWORDS.get(name)


def parse(sql: str) -> Query:
    try:
        statements = sqlglot.parse(sql, read="doris")
    except Exception as exc:  # sqlglot exposes several parser exception classes
        raise SqlGuardParseError("parse", f"Doris parse failed: {exc}") from exc
    expressions = [item for item in statements if item is not None]
    if len(expressions) != 1:
        raise SqlGuardParseError("single_statement", "exactly one SELECT is allowed")
    try:
        return _convert_query(cast(exp.Expression, expressions[0]))
    except SqlGuardParseError:
        raise
    except Exception as exc:
        # Fail closed on any AST shape this adapter cannot represent.
        raise SqlGuardParseError(
            "parse", f"Doris AST could not be normalised ({type(exc).__name__})"
        ) from exc


def dump(query: Query) -> tuple[str, list[Any]]:
    try:
        rendered, params = render_query(query, "doris")
        parsed = sqlglot.parse(rendered, read="doris")
        if len(parsed) != 1 or parsed[0] is None:
            raise SqlGuardParseError("writeback", "writeback produced multiple statements")
        return parsed[0].sql(dialect="doris"), params
    except SqlGuardParseError:
        raise
    except Exception as exc:
        raise SqlGuardParseError("writeback", f"Doris writeback failed: {exc}") from exc


def _convert_query(node: exp.Expression) -> Query:
    if isinstance(node, exp.Union):
        left = _convert_query(node.this)
        right = _convert_query(node.expression)
        left.unions.append(UnionPart(query=right, all=not bool(node.args.get("distinct"))))
        ctes = _convert_ctes(node.args.get("with_"))
        if ctes:
            left.ctes = [*ctes, *left.ctes]
        left.order_by = _convert_order(node.args.get("order"))
        left.limit = _limit_value(node.args.get("limit"), "limit")
        left.offset = _limit_value(node.args.get("offset"), "offset")
        return left
    if isinstance(node, exp.Select):
        return _convert_select(node)
    raise SqlGuardParseError("select_only", "only SELECT statements are allowed")


def _convert_select(select: exp.Select) -> Query:
    if select.args.get("into"):
        raise SqlGuardParseError("select_shape", "SELECT INTO is not allowed")
    if select.args.get("qualify"):
        raise SqlGuardParseError("select_shape", "QUALIFY is not allowed")
    if select.args.get("windows"):
        raise SqlGuardParseError("select_shape", "window clauses are not allowed")
    if select.args.get("locks"):
        raise SqlGuardParseError("select_shape", "row locking is not allowed")

    distinct = select.args.get("distinct")
    if distinct is not None and distinct.args.get("on") is not None:
        raise SqlGuardParseError("select_shape", "DISTINCT ON is not allowed")

    columns: list[SelectItem] = []
    for item in select.expressions:
        if isinstance(item, exp.Alias):
            columns.append(SelectItem(expr=_expr(item.this), alias=item.alias or None))
        else:
            columns.append(SelectItem(expr=_expr(item)))

    from_source: Source | None = None
    joins: list[Join] = []
    from_node = select.args.get("from_")
    if from_node is not None:
        from_source = _source(from_node.this)
    for raw in select.args.get("joins") or []:
        joins.append(_join(raw))

    where_node = select.args.get("where")
    having_node = select.args.get("having")
    group_node = select.args.get("group")
    return Query(
        columns=columns,
        from_=from_source,
        joins=joins,
        where=_expr(where_node.this) if where_node is not None else None,
        group_by=(
            [_expr(item) for item in group_node.expressions] if group_node is not None else []
        ),
        having=_expr(having_node.this) if having_node is not None else None,
        order_by=_convert_order(select.args.get("order")),
        limit=_limit_value(select.args.get("limit"), "limit"),
        offset=_limit_value(select.args.get("offset"), "offset"),
        ctes=_convert_ctes(select.args.get("with_")),
        distinct=distinct is not None,
    )


def _convert_ctes(with_node: exp.Expression | None) -> list[CTE]:
    if with_node is None:
        return []
    if with_node.args.get("recursive"):
        raise SqlGuardParseError("cte_shape", "WITH RECURSIVE is not allowed")
    ctes: list[CTE] = []
    for item in with_node.expressions:
        if not isinstance(item, exp.CTE):
            raise SqlGuardParseError("cte_shape", "unsupported CTE")
        query = item.this
        if not isinstance(query, (exp.Select, exp.Union)):
            raise SqlGuardParseError("read_only_cte", "CTEs may only contain SELECT statements")
        alias = item.args.get("alias")
        columns: tuple[str, ...] = ()
        name = ""
        if isinstance(alias, exp.TableAlias):
            name = alias.name
            columns = tuple(column.name for column in alias.args.get("columns") or [])
        if not name:
            raise SqlGuardParseError("cte_shape", "CTE is missing a name")
        ctes.append(
            CTE(
                name=name,
                query=_convert_query(query),
                columns=tuple(column for column in columns if column),
            )
        )
    return ctes


def _source(node: exp.Expression) -> Source:
    if isinstance(node, exp.Table):
        schema = node.db or node.catalog
        if node.db and node.catalog:
            schema = f"{node.catalog}.{node.db}"
        return TableSource(
            name=node.name,
            schema=str(schema) if schema else None,
            alias=node.alias or None,
        )
    if isinstance(node, exp.Subquery):
        return SubquerySource(
            query=_convert_query(node.this),
            alias=node.alias or None,
        )
    raise SqlGuardParseError("from_shape", "unsupported FROM item")


def _join(node: exp.Join) -> Join:
    side = node.args.get("side") or ""
    kind = node.args.get("kind") or ""
    joined = " ".join(part for part in (side, kind) if part).upper()
    if not joined:
        joined = "INNER"
    using = tuple(
        item.name if isinstance(item, exp.Identifier) else str(item)
        for item in node.args.get("using") or []
    )
    on = node.args.get("on")
    return Join(
        kind=joined,
        source=_source(node.this),
        on=_expr(on) if on is not None else None,
        using=using,
    )


def _convert_order(node: exp.Expression | None) -> list[OrderItem]:
    if node is None:
        return []
    items: list[OrderItem] = []
    for raw in node.expressions:
        if not isinstance(raw, exp.Ordered):
            raise SqlGuardParseError("order_shape", "unsupported ORDER BY item")
        nulls: TypingLiteral["first", "last"] | None = None
        if raw.args.get("nulls_first") is True:
            nulls = "first"
        elif raw.args.get("nulls_first") is False:
            nulls = "last"
        items.append(
            OrderItem(
                expr=_expr(raw.this),
                desc=bool(raw.args.get("desc")),
                nulls=nulls,
            )
        )
    return items


def _limit_value(node: exp.Expression | None, label: str) -> int | None:
    if node is None:
        return None
    value = node.args.get("expression")
    if not isinstance(value, exp.Literal) or value.is_string:
        raise SqlGuardParseError("limit_literal", f"{label.upper()} must be an integer")
    try:
        return int(value.this)
    except (TypeError, ValueError) as exc:
        raise SqlGuardParseError("limit_literal", f"{label.upper()} must be an integer") from exc


def _expr(node: exp.Expression) -> Expr:
    if isinstance(node, exp.Column):
        keyword_name = _current_date_function_name(node)
        if keyword_name is not None:
            return Function(name=keyword_name)
        table = node.table or None
        if node.db or node.catalog:
            raise SqlGuardParseError("cross_database", "multi-part column names are not allowed")
        if isinstance(node.this, exp.Star):
            return Star(qualifier=table)
        return ColumnRef(parts=tuple(part for part in (table, node.name) if part))
    if isinstance(node, exp.Star):
        return Star()
    if isinstance(node, exp.Literal):
        if node.is_string:
            return Literal(str(node.this), "string")
        text = str(node.this)
        try:
            number = Decimal(text)
        except InvalidOperation as exc:
            raise SqlGuardParseError("expression", "unsupported numeric literal") from exc
        literal_value: int | float = (
            int(number) if number == number.to_integral_value() else float(number)
        )
        return Literal(literal_value, "number")
    if isinstance(node, exp.Boolean):
        return Literal(bool(node.this), "bool")
    if isinstance(node, exp.Null):
        return Literal(None, "null")
    if isinstance(node, exp.Paren):
        return _expr(node.this)
    if isinstance(node, exp.Placeholder):
        return Parameter(None)
    if isinstance(node, exp.And):
        return BinaryOp("AND", _expr(node.this), _expr(node.expression))
    if isinstance(node, exp.Or):
        return BinaryOp("OR", _expr(node.this), _expr(node.expression))
    if isinstance(node, exp.Not):
        return UnaryOp("NOT", _expr(node.this))
    if isinstance(node, exp.Neg):
        return UnaryOp("-", _expr(node.this))
    for cls, operator in _COMPARISON_CLASSES + _ARITHMETIC_CLASSES:
        if isinstance(node, cls):
            return BinaryOp(operator, _expr(node.this), _expr(node.expression))
    if isinstance(node, exp.Like):
        return Like(value=_expr(node.this), pattern=_expr(node.expression))
    if isinstance(node, exp.ILike):
        raise SqlGuardParseError("expression", "ILIKE is not supported")
    if isinstance(node, exp.In):
        value = _expr(node.this)
        raw_query = node.args.get("query")
        if raw_query is not None:
            query_node = raw_query.this if isinstance(raw_query, exp.Subquery) else raw_query
            return InSubquery(value=value, query=_convert_query(query_node))
        return InExpr(
            value=value,
            items=tuple(_expr(item) for item in node.args.get("expressions") or []),
        )
    if isinstance(node, exp.Between):
        return Between(
            value=_expr(node.this),
            low=_expr(node.args["low"]),
            high=_expr(node.args["high"]),
        )
    if isinstance(node, exp.Is):
        other = node.expression
        if not isinstance(other, exp.Null):
            raise SqlGuardParseError("expression", "IS only supports NULL")
        return IsNull(value=_expr(node.this))
    if isinstance(node, exp.Case):
        conditions = tuple(
            (_expr(item.this), _expr(item.args["true"])) for item in node.args.get("ifs") or []
        )
        default = node.args.get("default")
        return Case(
            conditions=conditions,
            default=_expr(default) if default is not None else None,
        )
    if isinstance(node, exp.If):
        return Function(
            name="if",
            args=(
                _expr(node.this),
                _expr(node.args["true"]),
                _expr(node.args["false"]),
            ),
        )
    if isinstance(node, exp.Cast):
        return Cast(value=_expr(node.this), type_name=_type_name(node.to))
    if isinstance(node, exp.Extract):
        part = extract_part(str(node.this))
        return Extract(part=part, value=_expr(node.expression))
    if isinstance(node, exp.Tuple):
        return TupleExpr(items=tuple(_expr(item) for item in node.expressions))
    if isinstance(node, exp.Subquery):
        return SubqueryExpr(query=_convert_query(node.this))
    if isinstance(node, exp.Exists):
        query_node = node.this
        if isinstance(query_node, exp.Subquery):
            query_node = query_node.this
        return Exists(query=_convert_query(query_node))
    if isinstance(node, exp.Count):
        target = node.this
        if isinstance(target, exp.Distinct):
            return Function(
                name="count",
                args=tuple(_expr(item) for item in target.expressions),
                distinct=True,
            )
        if isinstance(target, exp.Star):
            return Function(name="count", star=True)
        return Function(name="count", args=(_expr(target),))
    if isinstance(node, exp.Anonymous):
        return Function(
            name=str(node.this).lower(),
            args=tuple(_expr(item) for item in node.expressions),
        )
    if isinstance(node, exp.TimeToStr):
        fmt = node.args.get("format")
        if not (isinstance(fmt, exp.Literal) and fmt.is_string):
            raise SqlGuardParseError("expression", "DATE_FORMAT requires a string format literal")
        date = _expr(_unwrap_temporal(node.this))
        return Function(name="date_format", args=(date, Literal(str(fmt.this), "string")))
    if isinstance(node, exp.TimestampTrunc):
        unit = _interval_unit_name(node.args.get("unit"))
        date = _expr(_unwrap_temporal(node.this))
        return Function(name="date_trunc", args=(date, Literal(unit, "string")))
    if isinstance(node, (exp.DateAdd, exp.DateSub)):
        name = "date_add" if isinstance(node, exp.DateAdd) else "date_sub"
        quantity = _expr(node.args["expression"])
        unit = _interval_unit_name(node.args.get("unit"))
        date = _expr(_unwrap_temporal(node.this))
        return Function(name=name, args=(date, IntervalExpr(quantity, unit)))
    if isinstance(node, exp.DateDiff):
        date1 = _expr(_unwrap_temporal(node.this))
        date2 = _expr(_unwrap_temporal(node.args["expression"]))
        return Function(name="datediff", args=(date1, date2))
    if isinstance(node, (exp.TsOrDsToDate, exp.TsOrDsToTimestamp)):
        return _expr(node.this)
    if isinstance(node, exp.Func):
        return _generic_function(node)
    if isinstance(node, exp.CurrentDate):
        return Function(name="current_date")
    if isinstance(node, exp.CurrentTimestamp):
        return Function(name="current_timestamp")
    raise SqlGuardParseError("expression", f"unsupported expression node: {type(node).__name__}")


def _generic_function(node: exp.Func) -> Function:
    name = node.sql_name().lower()
    args: list[Expr] = []
    this = node.args.get("this")
    if this is not None and not isinstance(this, exp.Star):
        args.append(_expr(this))
    if isinstance(node, exp.Substring):
        start = node.args.get("start")
        length = node.args.get("length")
        if start is not None:
            args.append(_expr(start))
        if length is not None:
            args.append(_expr(length))
    elif isinstance(node, exp.Round):
        decimals = node.args.get("decimals")
        if decimals is not None:
            args.append(_expr(decimals))
    else:
        args.extend(_expr(item) for item in node.args.get("expressions") or [])
    return Function(name=name, args=tuple(args))


def _type_name(node: exp.DataType) -> str:
    name = node.sql(dialect="doris")
    name = re.sub(r"\s+", " ", name.strip()).upper()
    if not _ALLOWED_TYPES.match(name):
        raise SqlGuardParseError("cast", f"cast type {name!r} is not allowed")
    return name
