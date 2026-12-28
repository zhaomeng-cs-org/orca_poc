"""Rule-first chart selection with a validated optional LLM suggestion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.schemas.query import ChartSeries, PreviewColumn

PROPORTION_TERMS = ("占比", "比例", "百分比", "份额", "构成")
CHART_TYPES = {"bar", "line", "pie", "table"}
MEASURE_TYPES = {"integer", "number", "float", "decimal"}
TIME_TYPES = {"timestamp", "date"}


@dataclass(frozen=True, slots=True)
class ChartDecision:
    chart_type: str
    x: str | None
    y: str | None
    series: list[ChartSeries] = field(default_factory=list)
    reason: str = ""


@dataclass(frozen=True, slots=True)
class ChartSuggestion:
    chart_type: str
    x: str | None = None
    y: str | None = None
    series: list[str] = field(default_factory=list)
    reason: str | None = None


class ChartSuggester(Protocol):
    async def suggest(
        self,
        *,
        question: str,
        rule_reason: str,
        columns: list[PreviewColumn],
        rows: list[list[Any]],
    ) -> ChartSuggestion | None: ...


def rule_chart(
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    question: str,
) -> ChartDecision:
    dimensions = [column for column in columns if column.type not in MEASURE_TYPES]
    measures = [column for column in columns if column.type in MEASURE_TYPES]
    time_dimensions = [column for column in dimensions if column.type in TIME_TYPES]
    non_time_dimensions = [column for column in dimensions if column.type not in TIME_TYPES]

    if len(dimensions) >= 2:
        return _table(columns, rows, "two or more dimensions -> table")
    if len(time_dimensions) == 1 and len(measures) == 1:
        return _single_series(
            "line",
            columns,
            rows,
            time_dimensions[0],
            measures[0],
            "time dimension with one measure -> line",
        )
    if (
        len(dimensions) == 1
        and len(measures) == 1
        and _is_proportion(question)
        and 0 < _distinct_count(columns, rows, dimensions[0].name) <= 8
    ):
        return _single_series(
            "pie",
            columns,
            rows,
            dimensions[0],
            measures[0],
            "proportion question with <=8 categories -> pie",
        )
    if len(non_time_dimensions) == 1 and len(measures) == 1:
        return _single_series(
            "bar",
            columns,
            rows,
            non_time_dimensions[0],
            measures[0],
            "single dimension and single measure -> bar",
        )
    return _table(columns, rows, "no rule matched -> table")


def finalize_chart(
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    question: str,
    suggestion: ChartSuggestion | None = None,
) -> ChartDecision:
    """Apply the deterministic rule, then validate an LLM suggestion.

    A suggestion is considered only when the rule already chose ``table``; it
    may never override a confident bar/line/pie rule. Every referenced column
    must exist in the actual result set and satisfy the suggested chart type.
    """

    rule = rule_chart(columns, rows, question)
    if rule.chart_type != "table" or suggestion is None:
        return rule
    error = _suggestion_error(columns, rows, suggestion)
    if error is not None:
        return ChartDecision(
            chart_type="table",
            x=rule.x,
            y=rule.y,
            series=rule.series,
            reason=f"{rule.reason}; LLM suggestion rejected: {error}",
        )
    if suggestion.chart_type == "table":
        return ChartDecision(
            chart_type="table",
            x=suggestion.x,
            y=suggestion.y,
            series=rule.series,
            reason=f"{rule.reason}; LLM suggestion accepted: table",
        )
    series_names = suggestion.series or ([suggestion.y] if suggestion.y else [])
    if suggestion.y and suggestion.y not in series_names:
        series_names = [suggestion.y, *series_names]
    return ChartDecision(
        chart_type=suggestion.chart_type,
        x=suggestion.x,
        y=suggestion.y,
        series=[_series(name, columns, rows) for name in series_names],
        reason=(
            f"{rule.reason}; LLM suggestion accepted after rule check"
            + (f": {suggestion.reason}" if suggestion.reason else "")
        ),
    )


def _suggestion_error(
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    suggestion: ChartSuggestion,
) -> str | None:
    if suggestion.chart_type not in CHART_TYPES:
        return f"unknown chart_type {suggestion.chart_type!r}"
    names = {column.name: column for column in columns}
    if suggestion.x is not None and suggestion.x not in names:
        return f"x column {suggestion.x!r} is not in the result set"
    if suggestion.y is not None and suggestion.y not in names:
        return f"y column {suggestion.y!r} is not in the result set"
    if suggestion.chart_type == "table":
        return None
    if suggestion.x is None or suggestion.y is None:
        return "x and y are required"
    x_column = names[suggestion.x]
    y_column = names[suggestion.y]
    if y_column.type not in MEASURE_TYPES:
        return f"y column {suggestion.y!r} is not a measure"
    if suggestion.chart_type == "line" and x_column.type not in TIME_TYPES:
        return f"line x column {suggestion.x!r} is not a time dimension"
    if suggestion.chart_type in {"bar", "pie"} and x_column.type in MEASURE_TYPES:
        return f"{suggestion.chart_type} x column {suggestion.x!r} is not a dimension"
    if suggestion.chart_type == "pie":
        categories = _distinct_count(columns, rows, suggestion.x)
        if categories > 8:
            return f"pie has {categories} categories (maximum 8)"
    for name in suggestion.series:
        column = names.get(name)
        if column is None:
            return f"series column {name!r} is not in the result set"
        if column.type not in MEASURE_TYPES:
            return f"series column {name!r} is not a measure"
    return None


def _single_series(
    chart_type: str,
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    x: PreviewColumn,
    y: PreviewColumn,
    reason: str,
) -> ChartDecision:
    return ChartDecision(
        chart_type=chart_type,
        x=x.name,
        y=y.name,
        series=[_series(y.name, columns, rows)],
        reason=reason,
    )


def _table(
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    reason: str,
) -> ChartDecision:
    return ChartDecision(
        chart_type="table",
        x=columns[0].name if columns else None,
        y=None,
        series=[_series(column.name, columns, rows) for column in columns],
        reason=reason,
    )


def _series(name: str, columns: list[PreviewColumn], rows: list[list[Any]]) -> ChartSeries:
    index = next(index for index, column in enumerate(columns) if column.name == name)
    return ChartSeries(name=name, data=[row[index] for row in rows])


def _distinct_count(
    columns: list[PreviewColumn],
    rows: list[list[Any]],
    name: str,
) -> int:
    index = next(index for index, column in enumerate(columns) if column.name == name)
    return len({row[index] for row in rows if row[index] is not None})


def _is_proportion(question: str) -> bool:
    return any(term in question for term in PROPORTION_TERMS)


__all__ = [
    "ChartDecision",
    "ChartSuggester",
    "ChartSuggestion",
    "finalize_chart",
    "rule_chart",
]
