"""PostgreSQL parser/serializer adapter built on pglast."""

from __future__ import annotations

import json
import re
from typing import Any
from typing import Literal as TypingLiteral

from pglast import parser, stream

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

_COMPARISONS = {"=", "<>", "!=", "<", "<=", ">", ">="}
_ARITHMETIC = {"+", "-", "*", "/", "%", "||"}
_ALLOWED_TYPES = re.compile(r"^[A-Za-z][A-Za-z0-9_ ]*(\([0-9, ]+\))?$")


def parse(sql: str) -> Query:
    try:
        document = json.loads(parser.parse_sql_json(sql))
    except Exception as exc:  # pglast exposes several parser exception classes
        raise SqlGuardParseError("parse", f"PostgreSQL parse failed: {exc}") from exc
    statements = document.get("stmts") or []
    if len(statements) != 1:
        raise SqlGuardParseError("single_statement", "exactly one SELECT is allowed")
    stmt = statements[0].get("stmt") or {}
    if "SelectStmt" not in stmt:
        raise SqlGuardParseError("select_only", "only SELECT statements are allowed")
    try:
        return _convert_select(stmt["SelectStmt"])
    except SqlGuardParseError:
        raise
    except Exception as exc:
        # Fail closed on any AST shape this adapter cannot represent.
        raise SqlGuardParseError(
            "parse", f"PostgreSQL AST could not be normalised ({type(exc).__name__})"
        ) from exc


def dump(query: Query) -> tuple[str, list[Any]]:
    try:
        rendered, params = render_query(query, "pg")
        parsed = parser.parse_sql(rendered)
        if len(parsed) != 1:
            raise SqlGuardParseError("writeback", "writeback produced multiple statements")
        return stream.RawStream()(parsed[0]), params
    except SqlGuardParseError:
        raise
    except Exception as exc:
        raise SqlGuardParseError("writeback", f"PostgreSQL writeback failed: {exc}") from exc


def _convert_select(stmt: dict[str, Any]) -> Query:
    ctes = _convert_ctes(stmt.get("withClause"))
    op = stmt.get("op") or "SETOP_NONE"
    if op != "SETOP_NONE":
        if op != "SETOP_UNION":
            raise SqlGuardParseError("set_operation", f"{op} is not supported")
        left = _convert_select(stmt["larg"])
        right = _convert_select(stmt["rarg"])
        if ctes:
            left.ctes = [*ctes, *left.ctes]
        left.unions.append(UnionPart(query=right, all=bool(stmt.get("all"))))
        left.order_by = _convert_order(stmt.get("sortClause"))
        left.limit = _limit_value(stmt.get("limitCount"), "limit")
        left.offset = _limit_value(stmt.get("limitOffset"), "offset")
        return left

    if stmt.get("valuesLists"):
        raise SqlGuardParseError("select_shape", "VALUES is not allowed")
    if stmt.get("intoClause"):
        raise SqlGuardParseError("select_shape", "SELECT INTO is not allowed")
    if stmt.get("lockingClause"):
        raise SqlGuardParseError("select_shape", "row locking is not allowed")
    if stmt.get("windowClause"):
        raise SqlGuardParseError("select_shape", "window clauses are not allowed")

    distinct = bool(stmt.get("distinctClause"))
    if stmt.get("distinctClause") and any(item for item in stmt["distinctClause"] if item):
        raise SqlGuardParseError("select_shape", "DISTINCT ON is not allowed")

    target_list = stmt.get("targetList") or []
    columns: list[SelectItem] = []
    for target in target_list:
        res = target.get("ResTarget") or {}
        if "val" not in res:
            raise SqlGuardParseError("select_shape", "empty select target")
        columns.append(SelectItem(expr=_expr(res["val"]), alias=res.get("name") or None))

    from_clause = stmt.get("fromClause") or []
    from_source: Source | None = None
    joins: list[Join] = []
    if from_clause:
        from_source, joins = _flatten_from(from_clause[0])
        for extra in from_clause[1:]:
            source, nested = _flatten_from(extra)
            joins.append(Join(kind="CROSS", source=source))
            joins.extend(nested)

    return Query(
        columns=columns,
        from_=from_source,
        joins=joins,
        where=_expr(stmt["whereClause"]) if stmt.get("whereClause") else None,
        group_by=[_expr(item) for item in stmt.get("groupClause") or []],
        having=_expr(stmt["havingClause"]) if stmt.get("havingClause") else None,
        order_by=_convert_order(stmt.get("sortClause")),
        limit=_limit_value(stmt.get("limitCount"), "limit"),
        offset=_limit_value(stmt.get("limitOffset"), "offset"),
        ctes=ctes,
        distinct=distinct,
    )


def _convert_ctes(clause: dict[str, Any] | None) -> list[CTE]:
    if not clause:
        return []
    if clause.get("recursive"):
        raise SqlGuardParseError("cte_shape", "WITH RECURSIVE is not allowed")
    ctes: list[CTE] = []
    for raw in clause.get("ctes") or []:
        cte = raw.get("CommonTableExpr") or {}
        name = cte.get("ctename") or ""
        query_node = cte.get("ctequery") or {}
        if "SelectStmt" not in query_node:
            raise SqlGuardParseError("read_only_cte", "CTEs may only contain SELECT statements")
        columns = tuple(
            str(item.get("String", {}).get("sval", "")) for item in cte.get("ctecolumns") or []
        )
        ctes.append(
            CTE(
                name=name,
                query=_convert_select(query_node["SelectStmt"]),
                columns=tuple(column for column in columns if column),
            )
        )
    return ctes


def _flatten_from(node: dict[str, Any]) -> tuple[Source, list[Join]]:
    if "JoinExpr" in node:
        join = node["JoinExpr"]
        left, joins = _flatten_from(join["larg"])
        right, nested = _flatten_from(join["rarg"])
        joins.append(
            Join(
                kind=_join_kind(join.get("jointype") or "JOIN_INNER"),
                source=right,
                on=_expr(join["quals"]) if join.get("quals") else None,
                using=tuple(
                    str(item.get("String", {}).get("sval", ""))
                    for item in join.get("usingClause") or []
                ),
            )
        )
        joins.extend(nested)
        return left, joins
    return _source(node), []


def _source(node: dict[str, Any]) -> Source:
    if "RangeVar" in node:
        raw = node["RangeVar"]
        schema = raw.get("schemaname") or raw.get("catalogname")
        if raw.get("catalogname") and raw.get("schemaname"):
            schema = f"{raw['catalogname']}.{raw['schemaname']}"
        alias = (raw.get("alias") or {}).get("aliasname") or None
        return TableSource(
            name=str(raw.get("relname") or ""),
            schema=str(schema) if schema else None,
            alias=alias,
        )
    if "RangeSubselect" in node:
        raw = node["RangeSubselect"]
        subquery = raw.get("subquery") or {}
        if "SelectStmt" not in subquery:
            raise SqlGuardParseError("select_shape", "FROM subquery is not a SELECT")
        alias = (raw.get("alias") or {}).get("aliasname") or None
        return SubquerySource(query=_convert_select(subquery["SelectStmt"]), alias=alias)
    raise SqlGuardParseError("from_shape", "unsupported FROM item")


def _join_kind(value: str) -> str:
    return {
        "JOIN_INNER": "INNER",
        "JOIN_LEFT": "LEFT",
        "JOIN_RIGHT": "RIGHT",
        "JOIN_FULL": "FULL",
    }.get(value, "INNER")


def _convert_order(clause: list[dict[str, Any]] | None) -> list[OrderItem]:
    items: list[OrderItem] = []
    for raw in clause or []:
        item = raw.get("SortBy") or {}
        nulls: TypingLiteral["first", "last"] | None = None
        if item.get("sortby_nulls") == "SORTBY_NULLS_FIRST":
            nulls = "first"
        elif item.get("sortby_nulls") == "SORTBY_NULLS_LAST":
            nulls = "last"
        items.append(
            OrderItem(
                expr=_expr(item["node"]),
                desc=item.get("sortby_dir") == "SORTBY_DESC",
                nulls=nulls,
            )
        )
    return items


def _limit_value(node: dict[str, Any] | None, label: str) -> int | None:
    if not node:
        return None
    if "A_Const" not in node:
        raise SqlGuardParseError("limit_literal", f"{label.upper()} must be an integer")
    const = node["A_Const"]
    if const.get("isnull"):
        return None
    ival = const.get("ival")
    if not isinstance(ival, dict):
        raise SqlGuardParseError("limit_literal", f"{label.upper()} must be an integer")
    return int(ival.get("ival", 0))


def _expr(node: dict[str, Any]) -> Expr:
    if "ColumnRef" in node:
        return _column_ref(node["ColumnRef"])
    if "A_Const" in node:
        return _literal(node["A_Const"])
    if "ParamRef" in node:
        return Parameter(None)
    if "A_Expr" in node:
        return _a_expr(node["A_Expr"])
    if "BoolExpr" in node:
        raw = node["BoolExpr"]
        op = {"AND_EXPR": "AND", "OR_EXPR": "OR", "NOT_EXPR": "NOT"}.get(raw.get("boolop") or "")
        if op is None:
            raise SqlGuardParseError("expression", "unsupported boolean expression")
        args = [_expr(item) for item in raw.get("args") or []]
        if op == "NOT":
            if len(args) != 1:
                raise SqlGuardParseError("expression", "NOT needs one operand")
            return UnaryOp("NOT", args[0])
        if len(args) < 2:
            raise SqlGuardParseError("expression", f"{op} needs two operands")
        result = args[0]
        for item in args[1:]:
            result = BinaryOp(op, result, item)
        return result
    if "NullTest" in node:
        raw = node["NullTest"]
        return IsNull(
            value=_expr(raw["arg"]),
            negated=raw.get("nulltesttype") == "IS_NOT_NULL",
        )
    if "FuncCall" in node:
        return _function(node["FuncCall"])
    if "TypeCast" in node:
        raw = node["TypeCast"]
        type_name = _type_name(raw.get("typeName") or {})
        return Cast(value=_expr(raw["arg"]), type_name=type_name)
    if "CaseExpr" in node:
        raw = node["CaseExpr"]
        conditions = tuple(
            (
                _expr(item["CaseWhen"]["expr"]),
                _expr(item["CaseWhen"]["result"]),
            )
            for item in raw.get("args") or []
        )
        default = _expr(raw["defresult"]) if raw.get("defresult") else None
        return Case(conditions=conditions, default=default)
    if "CoalesceExpr" in node:
        return Function(
            name="coalesce",
            args=tuple(_expr(item) for item in node["CoalesceExpr"].get("args") or []),
        )
    if "List" in node:
        return TupleExpr(items=tuple(_expr(item) for item in node["List"].get("items") or []))
    if "SubLink" in node:
        return _sublink(node["SubLink"])
    if "BooleanTest" in node:
        raise SqlGuardParseError("expression", "IS TRUE/FALSE tests are not supported")
    raise SqlGuardParseError(
        "expression", f"unsupported expression node: {next(iter(node), 'unknown')}"
    )


def _column_ref(raw: dict[str, Any]) -> Expr:
    fields = raw.get("fields") or []
    parts: list[str] = []
    for index, field in enumerate(fields):
        if "A_Star" in field:
            if index != len(fields) - 1:
                raise SqlGuardParseError("expression", "invalid star reference")
            return Star(qualifier=parts[0] if parts else None)
        if "String" not in field:
            raise SqlGuardParseError("expression", "invalid column reference")
        parts.append(str(field["String"].get("sval", "")))
    if not parts:
        raise SqlGuardParseError("expression", "empty column reference")
    if len(parts) > 2:
        raise SqlGuardParseError("cross_database", "multi-part column names are not allowed")
    return ColumnRef(parts=tuple(parts))


def _literal(raw: dict[str, Any]) -> Literal:
    if raw.get("isnull"):
        return Literal(None, "null")
    if "ival" in raw:
        value = raw["ival"]
        return Literal(int(value.get("ival", 0)) if isinstance(value, dict) else 0, "number")
    if "fval" in raw:
        value = raw["fval"]
        text = value.get("fval", "0") if isinstance(value, dict) else "0"
        return Literal(float(text), "number")
    if "sval" in raw:
        value = raw["sval"]
        return Literal(str(value.get("sval", "")) if isinstance(value, dict) else "", "string")
    if "boolval" in raw:
        value = raw["boolval"]
        flag = value.get("boolval", False) if isinstance(value, dict) else False
        return Literal(bool(flag), "bool")
    raise SqlGuardParseError("expression", "unsupported literal")


def _a_expr(raw: dict[str, Any]) -> Expr:
    kind = raw.get("kind") or ""
    names = [str(item.get("String", {}).get("sval", "")) for item in raw.get("name") or []]
    operator = names[-1] if names else ""
    if kind == "AEXPR_OP":
        if operator not in _COMPARISONS | _ARITHMETIC:
            raise SqlGuardParseError("operator", f"operator {operator!r} is not allowed")
        normalised = "<>" if operator == "!=" else operator
        return BinaryOp(normalised, _expr(raw["lexpr"]), _expr(raw["rexpr"]))
    if kind == "AEXPR_IN":
        left = _expr(raw["lexpr"])
        right = raw.get("rexpr") or {}
        if "SelectStmt" in right:
            return InSubquery(
                value=left,
                query=_convert_select(right["SelectStmt"]),
                negated=bool(names and names[0] == "<>"),
            )
        if "List" in right:
            return InExpr(
                value=left,
                items=tuple(_expr(item) for item in right["List"].get("items") or []),
                negated=bool(names and names[0] == "<>"),
            )
        raise SqlGuardParseError("expression", "IN needs a value list or subquery")
    if kind in {"AEXPR_LIKE", "AEXPR_NOT_LIKE"}:
        return Like(
            value=_expr(raw["lexpr"]),
            pattern=_expr(raw["rexpr"]),
            negated=kind == "AEXPR_NOT_LIKE",
        )
    if kind in {"AEXPR_BETWEEN", "AEXPR_NOT_BETWEEN"}:
        right = raw.get("rexpr") or {}
        items = (_expr(item) for item in (right.get("List") or {}).get("items") or [])
        values = list(items)
        if len(values) != 2:
            raise SqlGuardParseError("expression", "BETWEEN needs two bounds")
        return Between(
            value=_expr(raw["lexpr"]),
            low=values[0],
            high=values[1],
            negated=kind == "AEXPR_NOT_BETWEEN",
        )
    raise SqlGuardParseError("expression", f"unsupported expression kind {kind}")


def _function(raw: dict[str, Any]) -> Expr:
    names = [str(item.get("String", {}).get("sval", "")) for item in raw.get("funcname") or []]
    if not names:
        raise SqlGuardParseError("function", "empty function name")
    if len(names) > 1 and names[0] != "pg_catalog":
        raise SqlGuardParseError(
            "function", f"schema-qualified function {'.'.join(names)} is not allowed"
        )
    name = names[-1].lower()
    args = [_expr(item) for item in raw.get("args") or []]
    if name == "extract" and len(args) == 2 and isinstance(args[0], Literal):
        return Extract(part=extract_part(str(args[0].value)), value=args[1])
    return Function(
        name=name,
        args=tuple(args),
        distinct=bool(raw.get("agg_distinct")),
        star=bool(raw.get("agg_star")),
    )


def _sublink(raw: dict[str, Any]) -> Expr:
    subselect = raw.get("subselect") or {}
    if "SelectStmt" not in subselect:
        raise SqlGuardParseError("subquery", "subquery is not a SELECT")
    query = _convert_select(subselect["SelectStmt"])
    kind = raw.get("subLinkType") or ""
    if kind == "EXPR_SUBLINK":
        return SubqueryExpr(query=query)
    if kind == "EXISTS_SUBLINK":
        return Exists(query=query)
    if kind == "ANY_SUBLINK" and raw.get("testexpr"):
        return InSubquery(value=_expr(raw["testexpr"]), query=query)
    raise SqlGuardParseError("subquery", f"subquery form {kind} is not supported")


def _type_name(raw: dict[str, Any]) -> str:
    names = [str(item.get("String", {}).get("sval", "")) for item in raw.get("names") or []]
    if not names:
        raise SqlGuardParseError("cast", "empty cast type")
    name = names[-1].lower()
    if name == "int4":
        name = "integer"
    if name == "int8":
        name = "bigint"
    if name == "float8":
        name = "double precision"
    if not _ALLOWED_TYPES.match(name):
        raise SqlGuardParseError("cast", f"cast type {name!r} is not allowed")
    return name
