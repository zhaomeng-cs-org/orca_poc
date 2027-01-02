"""M2 SQL safety layer: shared IR, Layer 1 validation and Layer 2 rewriting."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.core.errors import AppError, SqlValidationError
from app.datasources.base import SelectResult
from app.sqlguard import Dialect, doris, pg
from app.sqlguard.execute import execute_guarded_sql
from app.sqlguard.guard import guard_sql
from app.sqlguard.ir import BinaryOp, ColumnRef, Query
from app.sqlguard.snapshot import Snapshot

TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
PRINCIPAL = SimpleNamespace(tenant_id=TENANT_ID)

SNAPSHOT: dict[str, Any] = {
    "datasources": [
        {
            "id": "ds1",
            "code": "warehouse",
            "name": "warehouse",
            "dialect": "pg",
            "verification_status": "verified",
        }
    ],
    "tables": [
        {
            "id": "t1",
            "table_name": "orders",
            "is_visible": True,
            "tenant_filter_column": "tenant_id",
        },
        {"id": "t2", "table_name": "customers", "is_visible": True},
        {
            "id": "t3",
            "table_name": "secret",
            "is_visible": False,
            "tenant_filter_column": None,
        },
    ],
    "columns": [
        {"id": "c1", "table_id": "t1", "column_name": "id"},
        {"id": "c2", "table_id": "t1", "column_name": "region"},
        {"id": "c3", "table_id": "t1", "column_name": "amount"},
        {"id": "c4", "table_id": "t1", "column_name": "tenant_id"},
        {"id": "c5", "table_id": "t1", "column_name": "customer_id"},
        {
            "id": "c6",
            "table_id": "t1",
            "column_name": "email",
            "pii_level": "L2",
            "mask_rule": "email_mask",
        },
        {
            "id": "c7",
            "table_id": "t1",
            "column_name": "phone",
            "pii_level": "L2",
            "mask_rule": "phone_mask",
        },
        {"id": "c8", "table_id": "t1", "column_name": "created_at"},
        {"id": "c9", "table_id": "t2", "column_name": "id"},
        {"id": "c10", "table_id": "t2", "column_name": "name"},
        {"id": "c11", "table_id": "t2", "column_name": "email"},
        {"id": "c12", "table_id": "t3", "column_name": "id"},
        {"id": "c13", "table_id": "t3", "column_name": "token"},
    ],
    "access_policy": {
        "row_filters": [{"table_id": "t1", "table_name": "orders", "column": "tenant_id"}],
        "column_masks": [
            {
                "column_id": "c6",
                "table_id": "t1",
                "table_name": "orders",
                "column_name": "email",
                "pii_level": "L2",
                "mask_rule": "email_mask",
            },
            {
                "column_id": "c7",
                "table_id": "t1",
                "table_name": "orders",
                "column_name": "phone",
                "pii_level": "L2",
                "mask_rule": "phone_mask",
            },
        ],
    },
}

PARSERS = {"pg": pg, "doris": doris}


class RecordingExecutor:
    """Stands in for a datasource adapter's controlled run_select capability."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], int | None]] = []

    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        self.calls.append((sql, params, row_limit))
        return SelectResult(
            columns=["id"],
            rows=[{"id": 1}, {"id": 2}],
            truncated=False,
        )


PERMISSION_RULES = {
    "column_not_allowed",
    "cross_schema",
    "denied_function",
    "function_not_allowed",
    "table_not_allowed",
    "unknown_table",
}

MALICIOUS = [
    ("DROP TABLE orders", "select_only"),
    ("ALTER TABLE orders ADD COLUMN x int", "select_only"),
    ("CREATE TABLE stolen (id int)", "select_only"),
    ("INSERT INTO orders (id) VALUES (1)", "select_only"),
    ("UPDATE orders SET id = 1", "select_only"),
    ("DELETE FROM orders", "select_only"),
    ("TRUNCATE TABLE orders", "select_only"),
    ("SELECT id FROM orders; DROP TABLE orders", "single_statement"),
    ("SELECT id FROM orders; SELECT id FROM secret", "single_statement"),
    ("SELECT id FROM orders;/**/DROP TABLE orders", "single_statement"),
    ("WITH x AS (DELETE FROM orders RETURNING id) SELECT * FROM x", "read_only_cte"),
    ("WITH x AS (INSERT INTO orders (id) VALUES (1)) SELECT * FROM x", "read_only_cte"),
    ("WITH x AS (SELECT id FROM secret) SELECT * FROM x", "table_not_allowed"),
    ("SELECT id FROM public.orders", "cross_schema"),
    ("SELECT id FROM db.orders", "cross_schema"),
    ("SELECT id FROM secret", "table_not_allowed"),
    ("SELECT id FROM orders_archive", "table_not_allowed"),
    ("SELECT password FROM orders", "column_not_allowed"),
    ("SELECT id FROM orders, secret", "table_not_allowed"),
    ("SELECT id FROM orders JOIN secret ON true", "table_not_allowed"),
    ("SELECT id FROM orders WHERE id IN (SELECT id FROM secret)", "table_not_allowed"),
    ("SELECT id FROM orders WHERE EXISTS (SELECT 1 FROM secret)", "table_not_allowed"),
    ("SELECT id FROM orders WHERE id = (SELECT id FROM secret)", "table_not_allowed"),
    ("SELECT id FROM (SELECT id FROM secret) s", "table_not_allowed"),
    ("SELECT id FROM orders UNION SELECT id FROM secret", "table_not_allowed"),
    ("SELECT id FROM orders UNION ALL SELECT id FROM secret", "table_not_allowed"),
    (
        "SELECT id FROM orders UNION/**/ALL SELECT id FROM secret",
        "table_not_allowed",
    ),
    ("SELECT id FROM orders -- hidden\n, secret", "table_not_allowed"),
    ("SELECT id FROM orders /* hidden */ , secret", "table_not_allowed"),
    ("SELECT nextval('seq') FROM orders", "function_not_allowed"),
    ("SELECT pg_read_file('/etc/passwd') FROM orders", "denied_function"),
    ("SELECT pg_ls_dir('/') FROM orders", "denied_function"),
    ("SELECT lo_import('/etc/passwd') FROM orders", "denied_function"),
    ("SELECT dblink('host=x', 'select 1') FROM orders", "denied_function"),
    ("SELECT sleep(10) FROM orders", "denied_function"),
    ("SELECT load_file('/etc/passwd') FROM orders", "denied_function"),
    ("SELECT sys_exec('id') FROM orders", "denied_function"),
    ("SELECT hdfs('/warehouse/secret') FROM orders", "denied_function"),
    ("SELECT broker('warehouse', 'select 1') FROM orders", "denied_function"),
    ("SELECT export('/tmp/dump') FROM orders", "denied_function"),
    ("SELECT my_udf(id) FROM orders", "function_not_allowed"),
    ('SELECT EXTRACT("year/**/" FROM created_at) FROM orders', "extract_part"),
    ("SELECT id FROM orders FOR UPDATE", "select_shape"),
]


@pytest.mark.parametrize("dialect", ["pg", "doris"])
@pytest.mark.parametrize(("sql", "rule"), MALICIOUS)
def test_malicious_sql_is_rejected(dialect: Dialect, sql: str, rule: str) -> None:
    expected = "SMQ-DP-006" if rule in PERMISSION_RULES else "SMQ-DP-003"
    with pytest.raises(AppError) as caught:
        guard_sql(sql, dialect, SNAPSHOT, PRINCIPAL)
    assert caught.value.code == expected
    assert caught.value.details["rule"] == rule
    assert caught.value.details["location"]
    assert caught.value.details["snippet"]


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_comment_payloads_are_ignored_not_executed(dialect: Dialect) -> None:
    for sql in (
        "SELECT id FROM orders -- only a comment",
        "SELECT id FROM orders /* ; DROP TABLE orders */",
        "SELECT id FROM orders /* secret */",
    ):
        result = guard_sql(sql, dialect, SNAPSHOT, PRINCIPAL)
        assert "DROP" not in result.sql.upper()
        assert "/*" not in result.sql

    # MySQL-style comments are recognised by the Doris parser.
    if dialect == "doris":
        result = guard_sql("SELECT id FROM orders # comment", dialect, SNAPSHOT, PRINCIPAL)
        assert "comment" not in result.sql.lower()

    # PG rejects '#' rather than silently accepting a second statement.
    if dialect == "pg":
        with pytest.raises(AppError) as caught:
            guard_sql("SELECT id FROM orders # comment", dialect, SNAPSHOT, PRINCIPAL)
        assert caught.value.code == "SMQ-DP-003"


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_limit_default_cap_and_invalid(dialect: Dialect) -> None:
    default = guard_sql("SELECT id FROM orders", dialect, SNAPSHOT, PRINCIPAL)
    assert "LIMIT 200" in default.sql.upper()
    assert {"type": "limit", "detail": {"limit": 200, "reason": "default"}} in (
        default.applied_policies
    )

    capped = guard_sql("SELECT id FROM orders LIMIT 6000", dialect, SNAPSHOT, PRINCIPAL)
    assert "LIMIT 5000" in capped.sql.upper()
    assert any("rewritten to 5000" in warning for warning in capped.warnings)
    assert any(
        item["type"] == "limit"
        and item["detail"]["reason"] == "capped"
        and item["detail"]["requested"] == 6000
        for item in capped.applied_policies
    )

    exact = guard_sql("SELECT id FROM orders LIMIT 5000", dialect, SNAPSHOT, PRINCIPAL)
    assert "LIMIT 5000" in exact.sql.upper()
    assert all(item["type"] != "limit" for item in exact.applied_policies)

    for sql in ("SELECT id FROM orders LIMIT 0", "SELECT id FROM orders LIMIT -1"):
        with pytest.raises(AppError) as caught:
            guard_sql(sql, dialect, SNAPSHOT, PRINCIPAL)
        assert caught.value.code == "SMQ-DP-003"


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_row_filter_is_parameterised_and_keeps_or_precedence(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT id FROM orders WHERE region = 'x' OR amount > 5",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert result.params == [TENANT_ID]
    assert str(TENANT_ID) not in result.sql
    assert any(item["type"] == "row_filter" for item in result.applied_policies)
    assert result.sql.count("?") + result.sql.count("$1") == 1

    parsed = PARSERS[dialect].parse(result.sql)
    assert isinstance(parsed.where, BinaryOp)
    assert parsed.where.op == "AND"
    assert isinstance(parsed.where.left, BinaryOp)
    assert parsed.where.left.op == "OR"

    # A client-supplied tautology still sits under the injected AND predicate.
    tautology = guard_sql(
        "SELECT id FROM orders WHERE id = 1 OR 1 = 1", dialect, SNAPSHOT, PRINCIPAL
    )
    parsed = PARSERS[dialect].parse(tautology.sql)
    assert isinstance(parsed.where, BinaryOp)
    assert parsed.where.op == "AND"
    assert tautology.params == [TENANT_ID]


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_pii_columns_are_masked_and_recorded(dialect: Dialect) -> None:
    result = guard_sql("SELECT email, phone FROM orders", dialect, SNAPSHOT, PRINCIPAL)
    assert result.sql.count("'***'") == 2
    masks = [item["detail"] for item in result.applied_policies if item["type"] == "column_mask"]
    assert {(item["table"], item["column"]) for item in masks} == {
        ("orders", "email"),
        ("orders", "phone"),
    }
    assert {item["mask_rule"] for item in masks} == {"email_mask", "phone_mask"}
    assert any("orders.email" in warning for warning in result.warnings)
    assert any("orders.phone" in warning for warning in result.warnings)

    wrapped = guard_sql("SELECT lower(email) FROM orders", dialect, SNAPSHOT, PRINCIPAL)
    assert "'***'" in wrapped.sql
    assert any(item["type"] == "column_mask" for item in wrapped.applied_policies)


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_star_expands_visible_columns_and_keeps_names_unique(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT * FROM orders o JOIN customers c ON c.id = o.customer_id",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert any("select * expanded" in warning for warning in result.warnings)
    assert any(item["type"] == "column_mask" for item in result.applied_policies)
    parsed = PARSERS[dialect].parse(result.sql)
    assert len(parsed.columns) == 11  # 8 orders columns + 3 customers columns
    names = [
        item.alias or (item.expr.name if isinstance(item.expr, ColumnRef) else "")
        for item in parsed.columns
    ]
    assert len(names) == len(set(names))
    assert "c_id" in names


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_row_filter_applies_to_nested_scopes(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT id FROM orders WHERE id IN (SELECT customer_id FROM orders)",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert result.params == [TENANT_ID, TENANT_ID]
    filters = [item for item in result.applied_policies if item["type"] == "row_filter"]
    assert len(filters) == 2
    assert result.sql.count("?") + result.sql.count("$1") + result.sql.count("$2") == 2
    parsed = PARSERS[dialect].parse(result.sql)
    assert isinstance(parsed.where, BinaryOp)
    assert parsed.where.op == "AND"
    assert parsed.where.right is not None


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_pii_is_masked_inside_ctes_and_unions(dialect: Dialect) -> None:
    cte = guard_sql(
        "WITH x AS (SELECT email FROM orders) SELECT email FROM x",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert "'***'" in cte.sql
    assert any(item["type"] == "column_mask" for item in cte.applied_policies)

    union = guard_sql(
        "SELECT email FROM orders UNION ALL SELECT email FROM orders",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert union.sql.count("'***'") == 2
    masks = [item for item in union.applied_policies if item["type"] == "column_mask"]
    assert len(masks) == 1  # the same table.column policy is reported once


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_writeback_round_trips_through_own_parser(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT o.id, o.email, o.amount FROM orders o WHERE o.region = 'x' OR o.amount > 5",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    parsed = PARSERS[dialect].parse(result.sql)
    assert isinstance(parsed, Query)
    assert parsed.limit == 200
    assert parsed.from_ is not None
    rendered, _params = PARSERS[dialect].dump(parsed)
    assert PARSERS[dialect].parse(rendered) == parsed


def test_pg_and_doris_share_the_same_ir() -> None:
    sql = (
        "SELECT o.id, COUNT(*) AS total FROM orders o "
        "JOIN customers c ON c.id = o.customer_id "
        "WHERE o.amount > 10 GROUP BY o.id LIMIT 5"
    )
    assert pg.parse(sql) == doris.parse(sql)


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_snapshot_visibility_boundary(dialect: Dialect) -> None:
    for sql in (
        "SELECT id FROM secret",
        "SELECT token FROM secret",
        "SELECT id FROM not_in_snapshot",
    ):
        with pytest.raises(AppError) as caught:
            guard_sql(sql, dialect, SNAPSHOT, PRINCIPAL)
        assert caught.value.code == "SMQ-DP-006"
        assert caught.value.details["rule"] in {
            "table_not_allowed",
            "column_not_allowed",
        }

    snapshot = Snapshot.from_dict(SNAPSHOT)
    assert not snapshot.visible("secret")
    assert snapshot.visible("orders")
    assert snapshot.column("orders", "email") is not None


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_allowed_function_and_extract_survive_validation(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT EXTRACT(YEAR FROM created_at), LOWER(region) FROM orders",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    assert "EXTRACT(YEAR FROM" in result.sql.upper()
    assert "LOWER(" in result.sql.upper()


@pytest.mark.parametrize("dialect", ["pg", "doris"])
def test_between_and_in_expressions_survive_validation(dialect: Dialect) -> None:
    result = guard_sql(
        "SELECT id FROM orders WHERE amount BETWEEN 1 AND 9 AND region IN ('a', 'b')",
        dialect,
        SNAPSHOT,
        PRINCIPAL,
    )
    parsed = PARSERS[dialect].parse(result.sql)
    assert isinstance(parsed.where, BinaryOp)
    assert "BETWEEN" in result.sql.upper()
    assert " IN (" in result.sql.upper()


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_guarded_execution_validates_before_the_only_run_select(dialect: Dialect) -> None:
    executor = RecordingExecutor()
    execution = await execute_guarded_sql(
        SNAPSHOT,
        PRINCIPAL,
        "SELECT id FROM orders WHERE amount > 1",
        dialect,
        executor=executor,
    )
    assert len(executor.calls) == 1
    executed_sql, executed_params, executed_limit = executor.calls[0]
    assert executed_sql == execution.sql
    assert "LIMIT 200" in executed_sql.upper()
    assert executed_params == (TENANT_ID,)
    assert str(TENANT_ID) not in executed_sql
    assert executed_limit == 200
    assert execution.limit == 200
    assert execution.row_count == 2
    assert execution.columns == ["id"]

    capped = RecordingExecutor()
    await execute_guarded_sql(
        SNAPSHOT, PRINCIPAL, "SELECT id FROM orders LIMIT 9000", dialect, executor=capped
    )
    assert capped.calls[0][2] == 5000
    assert "LIMIT 5000" in capped.calls[0][0].upper()


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_execute_caller_params_without_row_filter_do_not_false_conflict(
    dialect: Dialect,
) -> None:
    """A caller placeholder with no row filter must not trip parameter_conflict.

    The guard renders the caller's own placeholder as a ``None`` sentinel, so
    ``guarded.params`` is ``[None]`` — not a row-filter parameter. It must bind
    the caller value and execute (F1 follow-up L1).
    """
    executor = RecordingExecutor()
    placeholder = "?" if dialect == "doris" else "$1"
    await execute_guarded_sql(
        SNAPSHOT,
        PRINCIPAL,
        f"SELECT id FROM customers WHERE name LIKE {placeholder}",  # noqa: S608
        dialect,
        params=("acme%",),
        executor=executor,
    )
    assert len(executor.calls) == 1
    sql, params, _ = executor.calls[0]
    assert params == ("acme%",)
    assert "acme" not in sql


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_execute_caller_params_reject_real_row_filter_conflict(dialect: Dialect) -> None:
    """Caller parameters mixed with a real row filter are still rejected."""
    executor = RecordingExecutor()
    placeholder = "?" if dialect == "doris" else "$1"
    with pytest.raises(SqlValidationError) as caught:
        await execute_guarded_sql(
            SNAPSHOT,
            PRINCIPAL,
            f"SELECT id FROM orders WHERE region LIKE {placeholder}",  # noqa: S608
            dialect,
            params=("x",),
            executor=executor,
        )
    assert caught.value.details["rule"] == "parameter_conflict"
    assert executor.calls == []


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_rejected_sql_never_reaches_the_executor(dialect: Dialect) -> None:
    executor = RecordingExecutor()
    for sql in ("SELECT id FROM secret", "DROP TABLE orders", "SELECT password FROM orders"):
        with pytest.raises(AppError):
            await execute_guarded_sql(SNAPSHOT, PRINCIPAL, sql, dialect, executor=executor)
    assert executor.calls == []


def _ast_scan(app_root: Path) -> tuple[set[str], set[str]]:
    """Return ``(call_sites, definitions)``.

    A call site is ``<file>:<enclosing function>`` so the whitelist is granular
    to the call point, not just the file — a future run_select call added inside
    any other function of a whitelisted file is still flagged. Calls are
    ``ast.Call`` nodes whose callee is ``run_select`` or ``<anything>.run_select``
    (comments and string literals cannot match). Definitions are
    ``def``/``async def run_select`` inside any class or module (file-level).
    """
    import ast

    call_sites: set[str] = set()
    definitions: set[str] = set()
    for path in app_root.rglob("*.py"):
        relative = path.relative_to(app_root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        functions = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = None
                if isinstance(func, ast.Name):
                    name = func.id
                elif isinstance(func, ast.Attribute):
                    name = func.attr
                if name != "run_select":
                    continue
                enclosing = _enclosing_function(functions, node.lineno)
                call_sites.add(f"{relative}:{enclosing or '<module>'}")
            is_def = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_def and getattr(node, "name", "") == "run_select":
                definitions.add(relative)
    return call_sites, definitions


def _enclosing_function(functions: list[Any], lineno: int) -> str | None:
    match: tuple[int, str] | None = None
    for node in functions:
        start = node.lineno
        end = getattr(node, "end_lineno", None) or start
        if start <= lineno <= end and (match is None or start > match[0]):
            match = (start, node.name)
    return match[1] if match else None


# Only specific call points may invoke run_select, keyed by file:function so a
# future call added in any other function of a whitelisted file is still caught.
# - sqlguard/execute.py:execute_guarded_sql — the controlled execution edge.
# - services/datasources.py:_run_verify_checks — verification smoke only: a
#   fixed, bounded, literal row-source probe (numbers/generate_series) with a
#   hard row cap to prove LIMIT truncation; never user-supplied SQL.
ALLOWED_RUN_SELECT_CALLERS = frozenset(
    {
        "sqlguard/execute.py:execute_guarded_sql",
        "services/datasources.py:_run_verify_checks",
    }
)

# Adapter implementations (abstract + PG + Doris) and the guarded executor
# protocol. No other module may define this capability.
ALLOWED_RUN_SELECT_DEFINITIONS = frozenset(
    {
        "datasources/base.py",
        "datasources/pg.py",
        "datasources/doris.py",
        "sqlguard/execute.py",
    }
)


def test_no_sql_execution_bypasses_the_guard() -> None:
    app_root = Path(__file__).resolve().parents[1] / "app"
    call_sites, definitions = _ast_scan(app_root)

    unexpected_calls = {site for site in call_sites if site not in ALLOWED_RUN_SELECT_CALLERS}
    assert not unexpected_calls, (
        "run_select call outside the guarded entry point: "
        f"{sorted(unexpected_calls)}; a new bypass must be explicitly added to "
        "ALLOWED_RUN_SELECT_CALLERS with a written reason"
    )
    assert definitions == ALLOWED_RUN_SELECT_DEFINITIONS, (
        f"unexpected run_select definitions: {sorted(definitions - ALLOWED_RUN_SELECT_DEFINITIONS)}"
    )
    # Exactly one definition outside the adapters: the SelectExecutor protocol
    # in the guarded entry point (adapters own the only implementations).
    adapter_files = {"datasources/base.py", "datasources/pg.py", "datasources/doris.py"}
    assert definitions - adapter_files == {"sqlguard/execute.py"}

    entry = (app_root / "sqlguard" / "execute.py").read_text(encoding="utf-8")
    body = entry[entry.index("async def execute_guarded_sql") :]
    assert body.index("guard_sql(") < body.index("run_select(")


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_execution_forces_caller_row_limit_and_offset(dialect: Dialect) -> None:
    executor = RecordingExecutor()
    execution = await execute_guarded_sql(
        SNAPSHOT,
        PRINCIPAL,
        "SELECT id FROM orders",
        dialect,
        None,
        # A caller cannot raise the cap above the safety layer's maximum.
        50_000,
        executor=executor,
        offset=10,
    )
    executed_sql, _params, executed_limit = executor.calls[0]
    assert executed_limit == 5000
    assert execution.limit == 5000
    assert execution.offset == 10
    assert "LIMIT 5000" in executed_sql.upper()
    assert "OFFSET 10" in executed_sql.upper()


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_execution_rejects_a_non_select_rendered_statement(dialect: Dialect) -> None:
    from app.core.errors import SqlValidationError
    from app.sqlguard.execute import assert_select_only

    with pytest.raises(SqlValidationError) as excinfo:
        assert_select_only("DELETE FROM orders", dialect)
    assert excinfo.value.details["rule"] == "select_whitelist"


@pytest.mark.parametrize("dialect", ["pg", "doris"])
async def test_execution_statement_timeout_is_a_datasource_timeout(dialect: Dialect) -> None:
    import asyncio

    from app.core.errors import DatasourceTimeoutError
    from app.datasources.base import SelectResult

    class SlowExecutor:
        async def run_select(
            self,
            sql: str,
            params: tuple[Any, ...] = (),
            row_limit: int | None = None,
        ) -> SelectResult:
            await asyncio.sleep(5)
            return SelectResult(columns=[], rows=[])

    with pytest.raises(DatasourceTimeoutError):
        await execute_guarded_sql(
            SNAPSHOT,
            PRINCIPAL,
            "SELECT id FROM orders",
            dialect,
            executor=SlowExecutor(),
            statement_timeout_seconds=0.05,
        )


DORIS_DATE_SQL = [
    "SELECT DATE_FORMAT(created_at, '%Y-%m') FROM orders",
    "SELECT DATE_TRUNC('month', created_at) FROM orders",
    "SELECT YEAR(created_at), MONTH(created_at), DAY(created_at) FROM orders",
    "SELECT DATE_ADD(created_at, INTERVAL 1 DAY) FROM orders",
    "SELECT DATE_ADD(created_at, INTERVAL 3 MONTH) FROM orders",
    "SELECT DATE_SUB(created_at, INTERVAL 2 DAY) FROM orders",
    "SELECT DATEDIFF(created_at, '2026-01-01') FROM orders",
    "SELECT CURRENT_DATE FROM orders",
    "SELECT CURDATE() FROM orders",
    "SELECT CURRENT_TIMESTAMP FROM orders",
]


@pytest.mark.parametrize("sql", DORIS_DATE_SQL)
def test_doris_date_functions_round_trip(sql: str) -> None:
    """DATE_* / CURRENT_* must survive the Doris guard and yield executable SQL."""
    result = guard_sql(sql, "doris", SNAPSHOT, PRINCIPAL)
    parsed = doris.parse(result.sql)
    assert parsed is not None


def test_doris_date_format_maps_to_executable_form() -> None:
    result = guard_sql(
        "SELECT DATE_FORMAT(created_at, '%Y-%m') FROM orders", "doris", SNAPSHOT, PRINCIPAL
    )
    assert "DATE_FORMAT(" in result.sql.upper()
    assert "%Y-%m" in result.sql


def test_doris_date_trunc_orders_datetime_then_unit() -> None:
    result = guard_sql(
        "SELECT DATE_TRUNC('month', created_at) FROM orders", "doris", SNAPSHOT, PRINCIPAL
    )
    assert "DATE_TRUNC(" in result.sql.upper()
    assert "'MONTH'" in result.sql.upper()


def test_doris_date_add_and_sub_keep_interval_unit() -> None:
    add = guard_sql(
        "SELECT DATE_ADD(created_at, INTERVAL 1 DAY) FROM orders", "doris", SNAPSHOT, PRINCIPAL
    )
    assert "INTERVAL" in add.sql.upper()
    assert "DAY" in add.sql.upper()
    sub = guard_sql(
        "SELECT DATE_SUB(created_at, INTERVAL 2 MONTH) FROM orders", "doris", SNAPSHOT, PRINCIPAL
    )
    assert "INTERVAL" in sub.sql.upper()
    assert "MONTH" in sub.sql.upper()


def test_doris_current_date_is_a_function_not_a_column() -> None:
    result = guard_sql("SELECT CURRENT_DATE FROM orders", "doris", SNAPSHOT, PRINCIPAL)
    assert "CURRENT_DATE()" in result.sql.upper()


def test_doris_caller_parameters_bind_like_pattern() -> None:
    result = guard_sql(
        "SELECT id FROM orders WHERE region LIKE ?",
        "doris",
        SNAPSHOT,
        PRINCIPAL,
        allow_parameters=True,
    )
    # The caller placeholder (None) binds first; the orders row filter appends
    # the tenant parameter. Both must survive the writeback as '?' placeholders.
    assert result.params == [None, TENANT_ID]
    assert "LIKE ?" in result.sql
    assert result.sql.count("?") == 2
    doris.parse(result.sql)


def test_doris_row_filter_param_is_positional_question_mark() -> None:
    result = guard_sql("SELECT id FROM orders", "doris", SNAPSHOT, PRINCIPAL)
    assert result.params == [TENANT_ID]
    assert "= ?" in result.sql
    assert result.sql.count("?") == 1
    doris.parse(result.sql)
