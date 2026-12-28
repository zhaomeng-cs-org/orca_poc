"""Five read-only semantic tools over one immutable release snapshot.

No tool queries a database and every result is filtered by release visibility
before it reaches the model. The same functions are registered with an
AgentScope Toolkit so the tool surface is fixed rather than prompt-driven.
"""

from __future__ import annotations

import json
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import FunctionTool, ToolChunk, Toolkit


def _visible(item: dict[str, Any]) -> bool:
    return item.get("is_visible", True) is not False


class ToolCallBudgetExceededError(RuntimeError):
    """The turn tried to invoke more tools than the orchestrator allows."""

    def __init__(self, max_calls: int) -> None:
        self.max_calls = max_calls
        super().__init__(f"turn exceeded {max_calls} tool calls")


class ToolCallBudget:
    """Shared per-turn counter enforced before every toolkit invocation."""

    def __init__(self, max_calls: int) -> None:
        self.max_calls = max(0, int(max_calls))
        self.calls = 0

    def spend(self) -> None:
        self.calls += 1
        if self.calls > self.max_calls:
            raise ToolCallBudgetExceededError(self.max_calls)


class SemanticTools:
    def __init__(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot
        self.tables = [item for item in snapshot.get("tables") or [] if _visible(item)]
        self.table_by_name = {str(item.get("table_name")): item for item in self.tables}
        self.table_by_id = {str(item.get("id")): item for item in self.tables}
        self.columns = [
            item
            for item in snapshot.get("columns") or []
            if _visible(item) and str(item.get("table_id")) in self.table_by_id
        ]
        self.metrics = [item for item in snapshot.get("metrics") or [] if _visible(item)]

    def list_tables(self) -> list[dict[str, Any]]:
        return [
            {
                "id": str(item.get("id")),
                "name": str(item.get("table_name")),
                "business_name": item.get("business_name"),
                "comment": item.get("comment"),
                "grain": item.get("grain"),
            }
            for item in self.tables
        ]

    def get_table_schema(self, table: str) -> dict[str, Any] | None:
        target = self.table_by_name.get(table)
        if target is None:
            return None
        table_id = str(target.get("id"))
        return {
            "table": table,
            "business_name": target.get("business_name"),
            "columns": [
                {
                    "name": str(item.get("column_name")),
                    "data_type": item.get("data_type"),
                    "business_name": item.get("business_name"),
                    "semantic_type": item.get("semantic_type"),
                    "is_filterable": item.get("is_filterable", True),
                    "enum_values": list(item.get("enum_values") or []),
                    "synonyms": list(item.get("synonyms") or []),
                }
                for item in self.columns
                if str(item.get("table_id")) == table_id
            ],
        }

    def search_metrics(self, keyword: str) -> list[dict[str, Any]]:
        needle = keyword.strip().lower()
        matches: list[dict[str, Any]] = []
        for metric in self.metrics:
            terms = [
                str(metric.get("code", "")),
                str(metric.get("name", "")),
                *[str(term) for term in metric.get("synonyms") or []],
            ]
            if not needle or any(needle in term.lower() for term in terms):
                matches.append(self._metric_summary(metric))
        return matches

    def explain_metric(self, code: str) -> dict[str, Any] | None:
        for metric in self.metrics:
            if str(metric.get("code")) == code:
                summary = self._metric_summary(metric)
                summary["dimensions"] = list(metric.get("dimensions") or [])
                summary["format_config"] = dict(metric.get("format_config") or {})
                return summary
        return None

    def sample_values(self, column: str, limit: int = 20) -> list[Any]:
        safe_limit = max(1, min(int(limit), 20))
        for item in self.columns:
            if str(item.get("column_name")) == column:
                return list(item.get("enum_values") or [])[:safe_limit]
        return []

    def _metric_summary(self, metric: dict[str, Any]) -> dict[str, Any]:
        return {
            "code": str(metric.get("code")),
            "name": metric.get("name"),
            "expression_sql": metric.get("expression_sql"),
            "aggregation": metric.get("aggregation"),
            "time_column": metric.get("time_column"),
            "synonyms": list(metric.get("synonyms") or []),
        }

    def build_toolkit(self, *, max_calls: int = 20) -> Toolkit:
        tools = SemanticTools(self.snapshot)
        budget = ToolCallBudget(max_calls)

        async def list_tables() -> ToolChunk:
            """List tables visible in the active release."""
            budget.spend()
            return _chunk(tools.list_tables())

        async def get_table_schema(table: str) -> ToolChunk:
            """Return visible columns for one visible table."""
            budget.spend()
            return _chunk(tools.get_table_schema(table))

        async def search_metrics(keyword: str) -> ToolChunk:
            """Search visible metrics by code, name or synonym."""
            budget.spend()
            return _chunk(tools.search_metrics(keyword))

        async def sample_values(column: str, limit: int = 20) -> ToolChunk:
            """Return up to 20 snapshot-known sample values for a visible column."""
            budget.spend()
            return _chunk(tools.sample_values(column, limit))

        async def explain_metric(code: str) -> ToolChunk:
            """Explain one visible metric including its expression and dimensions."""
            budget.spend()
            return _chunk(tools.explain_metric(code))

        return Toolkit(
            tools=[
                FunctionTool(list_tables, is_read_only=True),
                FunctionTool(get_table_schema, is_read_only=True),
                FunctionTool(search_metrics, is_read_only=True),
                FunctionTool(sample_values, is_read_only=True),
                FunctionTool(explain_metric, is_read_only=True),
            ]
        )


def _chunk(payload: Any) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=json.dumps(payload, ensure_ascii=False, default=str))],
    )


__all__ = ["SemanticTools", "ToolCallBudget", "ToolCallBudgetExceededError"]
