"""Result formatting and rule-first chart selection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from app.query.charting import ChartSuggestion, finalize_chart, rule_chart
from app.query.formatting import PREVIEW_ROW_LIMIT, format_preview
from app.schemas.query import PreviewColumn
from app.sqlguard.execute import SqlExecution


def _preview(**kwargs: object) -> tuple[list[PreviewColumn], list[list[object]], int, bool]:
    execution = SqlExecution(sql="SELECT 1", **kwargs)  # type: ignore[arg-type]
    return format_preview(execution)


def test_preview_caps_at_200_and_reports_returned_row_count() -> None:
    rows = [{"n": index} for index in range(250)]
    columns, preview, row_count, truncated = _preview(columns=["n"], rows=rows)
    assert len(preview) == PREVIEW_ROW_LIMIT == 200
    assert row_count == 250
    assert truncated is True
    assert columns == [PreviewColumn(name="n", type="integer")]


def test_preview_marks_executor_truncation() -> None:
    _, preview, row_count, truncated = _preview(columns=["n"], rows=[{"n": 1}], truncated=True)
    assert len(preview) == 1
    assert row_count == 1
    assert truncated is True


def test_decimal_is_a_string_with_original_scale() -> None:
    columns, rows, _, _ = _preview(
        columns=["amount"],
        rows=[{"amount": Decimal("123.4500")}, {"amount": Decimal("1E+2")}],
    )
    assert columns[0].type == "number"
    assert rows == [["123.4500"], ["100"]]


def test_timestamps_are_iso8601_with_timezone_and_null_stays_null() -> None:
    naive = datetime(2026, 1, 2, 3, 4, 5)
    aware = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    columns, rows, _, _ = _preview(
        columns=["created_at", "updated_at", "note"],
        rows=[{"created_at": naive, "updated_at": aware, "note": None}],
    )
    assert columns[0].type == "timestamp"
    assert rows == [["2026-01-02T03:04:05+00:00", "2026-01-02T03:04:05+02:00", None]]
    assert datetime.fromisoformat(str(rows[0][0])).tzinfo is not None


def test_utc_naive_timestamp_is_explicitly_utc() -> None:
    _, rows, _, _ = _preview(
        columns=["created_at"],
        rows=[{"created_at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)}],
    )
    assert rows == [["2026-01-02T03:04:05+00:00"]]


def test_single_dimension_single_measure_is_bar() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [["a", 1], ["b", 2]]
    chart = rule_chart(columns, rows, "各渠道销售额")
    assert chart.chart_type == "bar"
    assert chart.x == "channel"
    assert chart.y == "gmv"
    assert chart.series[0].data == [1, 2]
    assert "single dimension" in chart.reason


def test_time_dimension_is_line() -> None:
    columns = [
        PreviewColumn(name="d", type="timestamp"),
        PreviewColumn(name="order_count", type="integer"),
    ]
    rows = [["2026-01-01T00:00:00+00:00", 3], ["2026-01-02T00:00:00+00:00", 5]]
    chart = rule_chart(columns, rows, "最近7天每天订单量")
    assert chart.chart_type == "line"
    assert (chart.x, chart.y) == ("d", "order_count")
    assert "time dimension" in chart.reason


def test_two_dimensions_are_table() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="status", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [["a", "paid", 1], ["b", "paid", 2]]
    chart = rule_chart(columns, rows, "各渠道各状态销售额")
    assert chart.chart_type == "table"
    assert chart.y is None
    assert "two or more dimensions" in chart.reason


def test_proportion_with_at_most_eight_categories_is_pie() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [["a", 1], ["b", 2], ["c", 3]]
    chart = rule_chart(columns, rows, "各渠道销售额占比")
    assert chart.chart_type == "pie"
    assert chart.x == "channel"
    assert chart.y == "gmv"


def test_proportion_with_more_than_eight_categories_is_not_pie() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [[f"channel-{index}", index] for index in range(9)]
    chart = rule_chart(columns, rows, "各渠道销售额占比")
    assert chart.chart_type == "bar"


def test_table_rule_accepts_valid_llm_suggestion() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="status", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [["a", "paid", 1], ["b", "paid", 2]]
    suggestion = ChartSuggestion(chart_type="bar", x="channel", y="gmv", reason="one measure")
    chart = finalize_chart(columns, rows, "各渠道各状态销售额", suggestion)
    assert chart.chart_type == "bar"
    assert chart.x == "channel"
    assert chart.y == "gmv"
    assert "accepted after rule check" in chart.reason


def test_table_rule_discards_invalid_llm_suggestion() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="gmv", type="number"),
        PreviewColumn(name="orders", type="integer"),
    ]
    rows = [["a", 1, 2], ["b", 2, 3]]
    suggestion = ChartSuggestion(chart_type="bar", x="missing", y="gmv")
    chart = finalize_chart(columns, rows, "各渠道销售额与订单量", suggestion)
    assert chart.chart_type == "table"
    assert "LLM suggestion rejected" in chart.reason


def test_llm_suggestion_never_overrides_non_table_rule() -> None:
    columns = [
        PreviewColumn(name="channel", type="string"),
        PreviewColumn(name="gmv", type="number"),
    ]
    rows = [["a", 1]]
    suggestion = ChartSuggestion(chart_type="pie", x="channel", y="gmv")
    chart = finalize_chart(columns, rows, "各渠道销售额", suggestion)
    assert chart.chart_type == "bar"
    assert "LLM suggestion" not in chart.reason
