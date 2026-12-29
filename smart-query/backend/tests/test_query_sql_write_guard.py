"""Structural guard: every ``dp_query_sql`` write sanitises stale references.

ADR-0007 guards imports; this is the audit-row analogue. ``drop_unknown_refs``
is mandatory before a row is written because a release snapshot can outlive the
datasource or release it references. The foreign keys would otherwise abort the
turn's terminal transaction.

The scan is AST-based (same approach as the ``run_select`` whitelist) so a new
write path fails CI even if no test exercises it yet. Do not whitelist a new
path: sanitise it.

**Boundary (read before trusting this test):** this is a *regression heuristic*,
not a structural guarantee. It only proves that, in the same function, a call
spelled ``drop_unknown_refs``/``_drop_unknown_refs`` (optionally via an import
alias from ``app.services.query_audit``) appears on an earlier line than
``upsert_sql_record`` (also alias-aware). Unless the literal call is
``QuerySql(...)`` / ``insert(QuerySql)`` / ``update(QuerySql)``, or raw SQL
passed to ``text()`` names ``dp_query_sql`` in an INSERT/UPDATE/DELETE, the scan
cannot see the write. Known bypasses, none used in production today:

* a dead ``if False:`` (or unreachable helper) containing the sanitiser;
* sanitising a *different* record than the one handed to the writer;
* indirection through ``getattr``/``functools.partial``/a local function alias;
* raw SQL not wrapped in ``text()`` (e.g. ``conn.execute("INSERT ...")``);
* Core/ORM writes through ``QuerySql.__table__``, ``bulk_insert_mappings`` etc.

New terminal write paths therefore still need human review; this test's job is
to catch the ordinary regression (a call added without sanitisation). The
docstring is mirrored in README §9, item “SQL 写入点结构守卫”.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
SANITIZER_CALLS = frozenset({"drop_unknown_refs", "_drop_unknown_refs"})
AUDIT_MODULES = frozenset({"app.services.query_audit"})
ALIASED_HELPERS = frozenset({"upsert_sql_record", *SANITIZER_CALLS})
RAW_SQL_WRITE = re.compile(
    r"\b(?:insert\s+into|update|delete\s+from)\s+dp_query_sql\b", re.IGNORECASE
)
EXPECTED_UPSERT_CALLERS = frozenset(
    {
        "app.services.query._apply_sql_audit",
        "app.services.query_audit.SqlTurnRecorder.prepare",
        "app.services.query_audit.SqlTurnRecorder.finish",
    }
)
RULE = "新终态写入必须经过引用净化（drop_unknown_refs）后，才能写 dp_query_sql"


@dataclass(frozen=True)
class WriteSite:
    module: str
    qualname: str
    path: str
    line: int

    def label(self) -> str:
        return f"{self.path}:{self.line} ({self.qualname})"


@dataclass
class ScanResult:
    #: Calls that reach the low-level writer (``upsert_sql_record``).
    upsert_callers: list[WriteSite]
    #: Direct ``QuerySql(...)`` constructions (must stay inside the writer).
    constructors: list[WriteSite]
    #: Upsert calls whose enclosing function never sanitised first.
    violations: list[WriteSite]
    #: Raw SQL strings (via ``text()``) that write dp_query_sql.
    raw_sql_writes: list[WriteSite]


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _expr_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _import_aliases(tree: ast.Module) -> dict[str, str]:
    """Map ``import x as y`` aliases of the audit helpers back to their names."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in AUDIT_MODULES:
            for imported in node.names:
                if imported.name in ALIASED_HELPERS and imported.asname:
                    aliases[imported.asname] = imported.name
    return aliases


def _string_constants(node: ast.AST) -> list[str]:
    return [
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    ]


def _direct_calls(function: ast.AST) -> list[ast.Call]:
    """Calls in this function body, excluding nested functions/classes."""

    found: list[ast.Call] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                found.append(child)
            walk(child)

    walk(function)
    return found


def _functions(tree: ast.Module) -> list[tuple[str, ast.AST]]:
    found: list[tuple[str, ast.AST]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{child.name}"
                found.append((qualname, child))
                visit(child, f"{qualname}.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return found


def scan_sources(sources: dict[str, str]) -> ScanResult:
    """Scan ``{path: source}`` for dp_query_sql writes and missing sanitisation."""
    result = ScanResult(upsert_callers=[], constructors=[], violations=[], raw_sql_writes=[])
    for path, source in sources.items():
        tree = ast.parse(source)
        aliases = _import_aliases(tree)
        module = (
            path.removesuffix(".py")
            .replace("app/", "app.", 1)
            .replace("/", ".")
            .removesuffix(".__init__")
        )
        for qualname, function in _functions(tree):
            calls = _direct_calls(function)
            sanitized_before = [
                call.lineno
                for call in calls
                if aliases.get(_call_name(call) or "", _call_name(call)) in SANITIZER_CALLS
            ]
            for call in calls:
                site = WriteSite(module, qualname, path, call.lineno)
                raw_name = _call_name(call)
                name = aliases.get(raw_name or "", raw_name)
                if name == "upsert_sql_record":
                    result.upsert_callers.append(site)
                    if not any(line < call.lineno for line in sanitized_before):
                        result.violations.append(site)
                elif name == "QuerySql" or (
                    name in {"insert", "update"}
                    and any(_expr_name(arg) == "QuerySql" for arg in call.args)
                ):
                    result.constructors.append(site)
                elif name == "text" and any(
                    RAW_SQL_WRITE.search(value) for value in _string_constants(call)
                ):
                    result.raw_sql_writes.append(site)
    return result


def _app_sources() -> dict[str, str]:
    root = APP_ROOT.parent
    return {
        str(path.relative_to(root)).replace("\\", "/"): path.read_text(encoding="utf-8")
        for path in sorted(APP_ROOT.rglob("*.py"))
    }


def test_all_dp_query_sql_writes_sanitise_refs() -> None:
    result = scan_sources(_app_sources())

    callers = {f"{site.module}.{site.qualname}" for site in result.upsert_callers}
    locations = ", ".join(site.label() for site in result.upsert_callers)
    assert callers == set(EXPECTED_UPSERT_CALLERS), (
        f"{RULE}。当前写入点：{locations}；未登记的写入点必须接入 "
        "drop_unknown_refs 并更新本测试的清单。"
    )
    assert not result.violations, f"{RULE}：" + ", ".join(
        site.label() for site in result.violations
    )
    assert [site.qualname for site in result.constructors] == ["upsert_sql_record"], (
        "dp_query_sql 只能由 upsert_sql_record 构造/更新；直接写表的路径无法被 "
        f"引用净化守卫覆盖。当前：{[s.label() for s in result.constructors]}"
    )
    assert result.raw_sql_writes == [], (
        "禁止用原生 SQL 写 dp_query_sql（text() 中的 INSERT/UPDATE/DELETE）："
        f"{[site.label() for site in result.raw_sql_writes]}"
    )


def test_guard_flags_an_unsanitised_new_write_path() -> None:
    """Teeth check: a plausible future write path without sanitisation is red."""
    synthetic = {
        "app/services/new_audit.py": (
            "async def write_terminal(session, turn, record):\n"
            "    await upsert_sql_record(session, turn_id=turn.id, tenant_id=turn.tenant_id)\n"
        )
    }
    result = scan_sources(synthetic)
    assert len(result.upsert_callers) == 1
    assert result.violations == result.upsert_callers


def test_guard_accepts_a_sanitised_new_write_path() -> None:
    synthetic = {
        "app/services/new_audit.py": (
            "async def write_terminal(session, tenant_id, record):\n"
            "    await drop_unknown_refs(session, tenant_id, record)\n"
            "    await upsert_sql_record(session, turn_id=record.turn_id, tenant_id=tenant_id)\n"
        )
    }
    result = scan_sources(synthetic)
    assert result.violations == []


def test_guard_resolves_import_aliases() -> None:
    synthetic = {
        "app/services/new_audit.py": (
            "from app.services.query_audit import upsert_sql_record as write_row\n"
            "async def write_terminal(session, turn, record):\n"
            "    await write_row(session, turn_id=turn.id, tenant_id=turn.tenant_id)\n"
        )
    }
    result = scan_sources(synthetic)
    assert len(result.upsert_callers) == 1
    assert result.violations == result.upsert_callers


def test_guard_flags_raw_sql_that_writes_dp_query_sql() -> None:
    synthetic = {
        "app/services/new_audit.py": (
            "async def write_terminal(session):\n"
            "    await session.execute(text('UPDATE dp_query_sql SET status = :s'))\n"
        )
    }
    result = scan_sources(synthetic)
    assert len(result.raw_sql_writes) == 1
    assert result.raw_sql_writes[0].qualname == "write_terminal"
