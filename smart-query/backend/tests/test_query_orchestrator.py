"""Orchestration contract tests: real snapshot/prompt/guard/execution, fake model text."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from app.core.config import Settings
from app.core.errors import SqlExecutionError
from app.datasources.base import SelectResult
from app.models.query import AuditQueryLog, QuerySession, QueryTurn
from app.models.rbac import Tenant, User
from app.query.generators import TurnContext
from app.query.llm import LlmMessage, LlmResult
from app.query.orchestrator import AgentTurnGenerator
from app.query.semantic_tools import SemanticTools, ToolCallBudgetExceededError
from app.schemas.query import (
    EVENT_ORDER,
    TERMINAL_EVENTS,
    ChartSpecEvent,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IntentEvent,
    RowsPreviewEvent,
    SemanticHitsEvent,
    SqlCheckedEvent,
    SqlDraftEvent,
    TurnEvent,
)
from app.services.query import finish_turn
from app.sqlguard.execute import SelectExecutor
from pydantic import SecretStr
from sqlalchemy import select
from sqlglot import exp

APP_DIR = Path(__file__).resolve().parents[1] / "app"

PROMPTS = {
    "intent": "INTENT-TEMPLATE $question",
    "plan": "PLAN-TEMPLATE $question $semantic_context",
    "sql": "SQL-SYSTEM-MARKER Question: $question Plan: $plan Context: $semantic_context",
    "format": "FORMAT-TEMPLATE $question",
}

DATASOURCE_ID = str(uuid.uuid4())


def _snapshot() -> dict[str, Any]:
    return {
        "prompts": dict(PROMPTS),
        "datasources": [{"id": DATASOURCE_ID, "dialect": "pg", "name": "test"}],
        "tables": [
            {
                "id": "t-orders",
                "table_name": "orders",
                "business_name": "订单",
                "comment": "订单明细",
                "grain": "one row per order",
                "model_id": "m-1",
                "datasource_id": DATASOURCE_ID,
                "is_visible": True,
            },
            {
                "id": "t-customers",
                "table_name": "customers",
                "business_name": "客户",
                "comment": "客户维表",
                "grain": "one row per customer",
                "model_id": "m-1",
                "datasource_id": DATASOURCE_ID,
                "is_visible": True,
            },
            {
                "id": "t-payroll",
                "table_name": "internal_payroll",
                "business_name": "工资",
                "is_visible": False,
            },
        ],
        "columns": [
            {
                "id": "c-created",
                "table_id": "t-orders",
                "column_name": "created_at",
                "data_type": "timestamp",
                "semantic_type": "time",
                "business_name": "下单时间",
                "is_visible": True,
            },
            {
                "id": "c-amount",
                "table_id": "t-orders",
                "column_name": "amount",
                "data_type": "numeric",
                "semantic_type": "measure",
                "business_name": "金额",
                "is_visible": True,
            },
            {
                "id": "c-channel",
                "table_id": "t-orders",
                "column_name": "channel",
                "data_type": "text",
                "semantic_type": "dimension",
                "business_name": "渠道",
                "synonyms": ["来源"],
                "enum_values": [f"channel-{index:02d}" for index in range(25)],
                "is_visible": True,
            },
            {
                "id": "c-status",
                "table_id": "t-orders",
                "column_name": "status",
                "data_type": "text",
                "semantic_type": "dimension",
                "business_name": "订单状态",
                "is_visible": True,
            },
            {
                "id": "c-customer",
                "table_id": "t-orders",
                "column_name": "customer_id",
                "data_type": "uuid",
                "semantic_type": "key",
                "business_name": "客户ID",
                "is_visible": True,
            },
            {
                "id": "c-note",
                "table_id": "t-orders",
                "column_name": "internal_note",
                "data_type": "text",
                "semantic_type": "dimension",
                "business_name": "内部备注",
                "enum_values": ["secret"],
                "is_visible": False,
            },
            {
                "id": "c-region",
                "table_id": "t-customers",
                "column_name": "region",
                "data_type": "text",
                "semantic_type": "dimension",
                "business_name": "地区",
                "enum_values": ["华东", "华南"],
                "is_visible": True,
            },
            {
                "id": "c-cust-created",
                "table_id": "t-customers",
                "column_name": "created_at",
                "data_type": "timestamp",
                "semantic_type": "time",
                "business_name": "注册时间",
                "is_visible": True,
            },
            {
                "id": "c-cust-id",
                "table_id": "t-customers",
                "column_name": "id",
                "data_type": "uuid",
                "semantic_type": "key",
                "is_visible": True,
            },
        ],
        "metrics": [
            {
                "id": "m-order-count",
                "code": "order_count",
                "name": "订单量",
                "expression_sql": "count(*)",
                "time_column": "orders.created_at",
                "synonyms": ["订单数"],
                "is_visible": True,
            },
            {
                "id": "m-gmv",
                "code": "gmv",
                "name": "成交总额",
                "expression_sql": "sum(orders.amount)",
                "time_column": "orders.created_at",
                "synonyms": ["销售额", "成交额", "GMV"],
                "is_visible": True,
            },
            {
                "id": "m-aov",
                "code": "avg_order_value",
                "name": "客单价",
                "expression_sql": "avg(orders.amount)",
                "time_column": "orders.created_at",
                "synonyms": ["平均订单金额"],
                "is_visible": True,
            },
            {
                "id": "m-customer-count",
                "code": "customer_count",
                "name": "客户数",
                "expression_sql": "count(*)",
                "time_column": "customers.created_at",
                "synonyms": ["客户数量", "新增客户"],
                "is_visible": True,
            },
            {
                "id": "m-secret",
                "code": "secret_margin",
                "name": "秘密毛利",
                "expression_sql": "sum(orders.amount)",
                "synonyms": ["secret"],
                "is_visible": False,
            },
        ],
        "synonyms": [],
        "access_policy": {"row_filters": [], "column_masks": []},
    }


class FakeLlmClient:
    """Replaces only the model's SQL text; everything else stays real."""

    def __init__(
        self,
        responses: list[str] | dict[str, str] | None = None,
        *,
        delay: float = 0.0,
    ) -> None:
        self.responses = responses
        self.delay = delay
        self.calls: list[tuple[str, list[LlmMessage]]] = []

    async def complete(
        self,
        role: str,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmResult:
        self.calls.append((role, list(messages)))
        if self.delay:
            await asyncio.sleep(self.delay)
        text = self._next_text(messages)
        return LlmResult(text=text, input_tokens=11, output_tokens=7, time_seconds=0.01)

    def _next_text(self, messages: list[LlmMessage]) -> str:
        if isinstance(self.responses, dict):
            question = _question_from(messages)
            return self.responses[question]
        if isinstance(self.responses, list):
            if not self.responses:
                raise AssertionError("fake model ran out of responses")
            return self.responses.pop(0)
        raise AssertionError("fake model has no responses configured")

    @property
    def system_prompts(self) -> list[str]:
        return [
            message.content
            for _, messages in self.calls
            for message in messages
            if message.role == "system"
        ]

    @property
    def call_count(self) -> int:
        return len(self.calls)


class FakeExecutor:
    def __init__(self, *, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls = 0

    async def run_select(
        self,
        sql: str,
        params: Any = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        del params, row_limit
        self.calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise SqlExecutionError("simulated execution failure")
        return SelectResult(columns=["v"], rows=[{"v": 42}])


class FakeProvider:
    def __init__(self, executor: FakeExecutor | None = None) -> None:
        self.executor = executor or FakeExecutor()
        self.opens = 0
        self.closes = 0

    async def open(self, snapshot: dict[str, Any]) -> SelectExecutor:
        del snapshot
        self.opens += 1
        return self.executor

    async def close(self, executor: SelectExecutor) -> None:
        del executor
        self.closes += 1


def _question_from(messages: list[LlmMessage]) -> str:
    for message in reversed(messages):
        if message.role != "user":
            continue
        try:
            payload = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("question"), str):
            return str(payload["question"])
    raise AssertionError("no question in model payload")


def _context(
    question: str,
    *,
    clarification: str | None = None,
    snapshot: dict[str, Any] | None = None,
) -> TurnContext:
    return TurnContext(
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        release_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        question=question,
        clarification=clarification,
        history=(),
        release_snapshot=snapshot or _snapshot(),
    )


async def _drain(generator: AgentTurnGenerator, ctx: TurnContext) -> list[TurnEvent]:
    return [event async for event in generator.run(ctx)]


def _generator(
    responses: list[str] | dict[str, str],
    *,
    delay: float = 0.0,
    max_calls: int = 3,
    timeout: float = 25.0,
    provider: FakeProvider | None = None,
) -> tuple[AgentTurnGenerator, FakeLlmClient, FakeProvider]:
    client = FakeLlmClient(responses, delay=delay)
    fake_provider = provider or FakeProvider()
    generator = AgentTurnGenerator(
        Settings(turn_llm_max_calls=max_calls, turn_llm_timeout_seconds=timeout),
        llm_client=client,
        executor_provider=fake_provider,
    )
    return generator, client, fake_provider


def _terminal(events: list[TurnEvent]) -> TurnEvent:
    terminals = [event for event in events if isinstance(event, TERMINAL_EVENTS)]
    assert len(terminals) == 1, [event.event_name for event in events]
    assert events[-1] is terminals[0]
    return terminals[0]


def _assert_contract(events: list[TurnEvent]) -> None:
    assert events
    assert events[0].event_name == "accepted"
    ranks = [EVENT_ORDER[type(event)] for event in events]
    assert ranks == sorted(ranks)
    assert len(set(ranks)) == len(ranks)
    _terminal(events)


# (question, sql the fake model returns, expected metric, expected agg,
#  time column, time kind, group-by dimension)
GOLDEN_CASES: list[tuple[str, str, str, str, str | None, str | None, str | None]] = [
    (
        "最近7天订单量",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '7 days'",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "上个月销售额",
        "SELECT sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '30 days'",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "本月GMV",
        "SELECT sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= date_trunc('month', now())",
        "gmv",
        "sum",
        "orders.created_at",
        "month",
        None,
    ),
    (
        "今天成交额",
        "SELECT sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '1 day'",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "最近30天客单价",
        "SELECT avg(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '30 days'",
        "avg_order_value",
        "avg",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "各渠道订单数",
        "SELECT orders.channel AS channel, count(*) AS v FROM orders GROUP BY orders.channel",
        "order_count",
        "count",
        None,
        None,
        "channel",
    ),
    (
        "按地区统计客户数",
        "SELECT customers.region AS region, count(*) AS v FROM customers GROUP BY customers.region",
        "customer_count",
        "count",
        None,
        None,
        "region",
    ),
    (
        "上周订单量",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '7 days'",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "近7天各来源的销售额",
        "SELECT orders.channel AS channel, sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '7 days' "
        "GROUP BY orders.channel",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        "channel",
    ),
    (
        "上个月的订单数",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '30 days'",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "最近7天平均订单金额",
        "SELECT avg(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '7 days'",
        "avg_order_value",
        "avg",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "本月各渠道GMV",
        "SELECT orders.channel AS channel, sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= date_trunc('month', now()) "
        "GROUP BY orders.channel",
        "gmv",
        "sum",
        "orders.created_at",
        "month",
        "channel",
    ),
    (
        "今天订单量",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '1 day'",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "最近30天销售额按渠道",
        "SELECT orders.channel AS channel, sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '30 days' "
        "GROUP BY orders.channel",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        "channel",
    ),
    (
        "上季度客户数",
        "SELECT count(*) AS v FROM customers "
        "WHERE customers.created_at >= now() - interval '90 days'",
        "customer_count",
        "count",
        "customers.created_at",
        "relative",
        None,
    ),
    (
        "今年订单量",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= date_trunc('year', now())",
        "order_count",
        "count",
        "orders.created_at",
        "year",
        None,
    ),
    (
        "近3天成交额",
        "SELECT sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '3 days'",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "昨天订单数",
        "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '2 days'",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        None,
    ),
    (
        "按订单状态统计订单量",
        "SELECT orders.status AS status, count(*) AS v FROM orders GROUP BY orders.status",
        "order_count",
        "count",
        None,
        None,
        "status",
    ),
    (
        "各地区的成交额",
        "SELECT customers.region AS region, sum(orders.amount) AS v "
        "FROM orders JOIN customers ON customers.id = orders.customer_id "
        "GROUP BY customers.region",
        "gmv",
        "sum",
        None,
        None,
        "region",
    ),
    (
        "最近7天每天订单量",
        "SELECT date_trunc('day', orders.created_at) AS d, count(*) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '7 days' GROUP BY d",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        "day",
    ),
    (
        "本月客单价",
        "SELECT avg(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= date_trunc('month', now())",
        "avg_order_value",
        "avg",
        "orders.created_at",
        "month",
        None,
    ),
    (
        "上周各渠道销售额",
        "SELECT orders.channel AS channel, sum(orders.amount) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '7 days' "
        "GROUP BY orders.channel",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        "channel",
    ),
    (
        "最近14天客户数",
        "SELECT count(*) AS v FROM customers "
        "WHERE customers.created_at >= now() - interval '14 days'",
        "customer_count",
        "count",
        "customers.created_at",
        "relative",
        None,
    ),
    (
        "今天各渠道订单数",
        "SELECT orders.channel AS channel, count(*) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '1 day' "
        "GROUP BY orders.channel",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        "channel",
    ),
    (
        "上个月每天的销售额",
        "SELECT date_trunc('day', orders.created_at) AS d, sum(orders.amount) AS v "
        "FROM orders WHERE orders.created_at >= now() - interval '30 days' GROUP BY d",
        "gmv",
        "sum",
        "orders.created_at",
        "relative",
        "day",
    ),
    (
        "近7天各订单状态的订单量",
        "SELECT orders.status AS status, count(*) AS v FROM orders "
        "WHERE orders.created_at >= now() - interval '7 days' "
        "GROUP BY orders.status",
        "order_count",
        "count",
        "orders.created_at",
        "relative",
        "status",
    ),
    (
        "按渠道看客单价",
        "SELECT orders.channel AS channel, avg(orders.amount) AS v FROM orders "
        "GROUP BY orders.channel",
        "avg_order_value",
        "avg",
        None,
        None,
        "channel",
    ),
    (
        "最近7天新增客户",
        "SELECT count(*) AS v FROM customers "
        "WHERE customers.created_at >= now() - interval '7 days'",
        "customer_count",
        "count",
        "customers.created_at",
        "relative",
        None,
    ),
    (
        "本月各地区的客户数量",
        "SELECT customers.region AS region, count(*) AS v FROM customers "
        "WHERE customers.created_at >= date_trunc('month', now()) "
        "GROUP BY customers.region",
        "customer_count",
        "count",
        "customers.created_at",
        "month",
        "region",
    ),
]


@pytest.mark.parametrize(
    ("question", "sql", "metric", "aggregate", "time_column", "time_kind", "dimension"),
    GOLDEN_CASES,
    ids=[case[0] for case in GOLDEN_CASES],
)
async def test_golden_question_structural_ir(
    question: str,
    sql: str,
    metric: str,
    aggregate: str,
    time_column: str | None,
    time_kind: str | None,
    dimension: str | None,
) -> None:
    generator, client, provider = _generator({question: json.dumps({"sql": sql})})
    events = await _drain(generator, _context(question))
    _assert_contract(events)
    assert isinstance(events[-1], DoneEvent)

    intent = next(event for event in events if isinstance(event, IntentEvent))
    assert intent.intent == "query"
    assert metric in {entity["code"] for entity in intent.entities if entity["type"] == "metric"}
    hits = next(event for event in events if isinstance(event, SemanticHitsEvent))
    assert metric in {item.code for item in hits.metrics}

    checked = next(event for event in events if isinstance(event, SqlCheckedEvent))
    tree = sqlglot.parse_one(checked.sql_rewritten, read="postgres")
    assert {table.name for table in tree.find_all(exp.Table)} >= _expected_tables(sql)
    aggregates = {type(node).__name__.lower() for node in tree.find_all(exp.AggFunc)}
    assert aggregate in aggregates
    if dimension == "day":
        group = tree.find(exp.Group)
        assert group is not None
        assert "date_trunc" in checked.sql_rewritten.lower()
        assert "d" in group.sql().lower()
    elif dimension is not None:
        group = tree.find(exp.Group)
        assert group is not None
        assert dimension in group.sql().lower()

    where = tree.find(exp.Where)
    if time_column is None:
        assert where is None
    else:
        assert where is not None
        assert time_column.split(".")[-1] in {column.name for column in where.find_all(exp.Column)}
        if time_kind == "relative":
            assert "interval" in where.sql().lower()
        else:
            assert str(time_kind) in where.sql().lower()

    draft = next(event for event in events if isinstance(event, SqlDraftEvent))
    assert draft.sql == sql
    assert client.call_count == 1
    assert provider.executor.calls == 1
    preview = next(event for event in events if isinstance(event, RowsPreviewEvent))
    assert preview.rows == [[42]]
    chart = next(event for event in events if isinstance(event, ChartSpecEvent))
    assert chart.chart_type in {"bar", "table"}


def _expected_tables(sql: str) -> set[str]:
    return {table.name for table in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)}


async def test_self_correction_feeds_error_and_succeeds_on_second_sql() -> None:
    valid = "SELECT count(*) AS v FROM orders"
    generator, client, provider = _generator(
        ["SELECT nonexistent FROM orders", json.dumps({"sql": valid})]
    )
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    assert isinstance(events[-1], DoneEvent)
    assert client.call_count == 2
    assert provider.executor.calls == 1
    draft = next(event for event in events if isinstance(event, SqlDraftEvent))
    assert draft.sql == valid


async def test_three_invalid_sql_returns_dp_003_without_execution() -> None:
    generator, client, provider = _generator(["SELECT count( FROM orders"] * 3)
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "SMQ-DP-003"
    assert client.call_count == 3
    assert provider.opens == 0
    assert provider.executor.calls == 0


async def test_execution_error_is_retried_then_succeeds() -> None:
    valid = "SELECT count(*) AS v FROM orders"
    provider = FakeProvider(FakeExecutor(fail_times=1))
    generator, client, _ = _generator([valid, valid], provider=provider)
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    assert isinstance(events[-1], DoneEvent)
    assert client.call_count == 2
    assert provider.executor.calls == 2


async def test_execution_errors_exhaust_retries_with_dp_005() -> None:
    valid = "SELECT count(*) AS v FROM orders"
    provider = FakeProvider(FakeExecutor(fail_times=3))
    generator, client, _ = _generator([valid, valid, valid], provider=provider)
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "SMQ-DP-005"
    assert client.call_count == 3
    assert provider.executor.calls == 3


async def test_call_budget_exceeded_returns_dp_004() -> None:
    generator, client, provider = _generator(
        ["SELECT count( FROM orders"] * 5,
        max_calls=2,
    )
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "SMQ-DP-004"
    assert error.details["reason"] == "llm_call_budget_exceeded"
    assert client.call_count == 2
    assert provider.executor.calls == 0


async def test_turn_timeout_returns_dp_004_before_any_result() -> None:
    generator, client, provider = _generator(
        {case[0]: json.dumps({"sql": case[1]}) for case in GOLDEN_CASES},
        delay=0.3,
        timeout=0.05,
    )
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "SMQ-DP-004"
    assert error.details["reason"] == "timeout"
    assert client.call_count >= 1
    assert provider.executor.calls == 0


async def test_missing_prompt_template_stops_before_any_model_call() -> None:
    snapshot = _snapshot()
    del snapshot["prompts"]["sql"]
    generator, client, provider = _generator({}, provider=FakeProvider())
    events = await _drain(generator, _context("最近7天订单量", snapshot=snapshot))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.details["reason"] == "prompt_template_missing"
    assert error.details["prompt_code"] == "sql"
    assert client.call_count == 0
    assert provider.executor.calls == 0
    assert [event.event_name for event in events] == ["accepted", "error"]


async def test_prompt_comes_from_release_snapshot_not_inline_code() -> None:
    sql = "SELECT count(*) AS v FROM orders"
    snapshot = _snapshot()
    snapshot["prompts"]["sql"] = "CUSTOM-SNAPSHOT-PROMPT $question | $plan"
    generator, client, _ = _generator(
        {"最近7天订单量": json.dumps({"sql": sql})},
    )
    generator = AgentTurnGenerator(
        Settings(),
        llm_client=client,
        executor_provider=FakeProvider(),
    )
    events = await _drain(generator, _context("最近7天订单量", snapshot=snapshot))
    assert isinstance(events[-1], DoneEvent)
    system_prompt = client.system_prompts[-1]
    assert "CUSTOM-SNAPSHOT-PROMPT" in system_prompt
    assert "最近7天订单量" in system_prompt
    assert "SQL-SYSTEM-MARKER" not in system_prompt


async def test_unregistered_metric_clarifies_without_model_call() -> None:
    generator, client, provider = _generator({})
    events = await _drain(generator, _context("最近7天北极星指标"))
    _assert_contract(events)
    terminal = events[-1]
    assert isinstance(terminal, ClarifyEvent)
    assert terminal.field == "metric"
    assert client.call_count == 0
    assert provider.executor.calls == 0


def test_tools_only_expose_visible_snapshot_items() -> None:
    tools = SemanticTools(_snapshot())
    assert {table["table_name"] for table in tools.tables} == {"orders", "customers"}
    assert tools.get_table_schema("internal_payroll") is None
    schema = tools.get_table_schema("orders")
    assert schema is not None
    assert "internal_note" not in {column["name"] for column in schema["columns"]}
    assert tools.search_metrics("secret") == []
    assert tools.explain_metric("secret_margin") is None
    assert tools.sample_values("internal_note") == []
    assert len(tools.sample_values("channel", 100)) == 20
    assert tools.sample_values("region", 0) == ["华东"]


async def test_tool_call_budget_blocks_extra_tool_calls() -> None:
    toolkit = SemanticTools(_snapshot()).build_toolkit(max_calls=1)
    tool = await toolkit.get_tool("list_tables")
    assert tool is not None
    chunk = tool.call()
    assert hasattr(chunk, "__await__")
    await chunk
    with pytest.raises(ToolCallBudgetExceededError) as exc_info:
        await tool.call()
    assert exc_info.value.max_calls == 1


async def test_forbidden_sql_warns_with_original_sql_and_identifier(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    sql = "SELECT orders.internal_note FROM orders"
    generator, _, provider = _generator({"最近7天订单量": json.dumps({"sql": sql})})
    events = await _drain(generator, _context("最近7天订单量"))
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == "SMQ-DP-006"
    assert provider.executor.calls == 0

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "turn_sql_forbidden" in text
    assert sql in text
    assert "orders.internal_note" in text
    assert "column_not_allowed" in text


async def test_forbidden_sql_is_written_to_audit_log(query_app: Any) -> None:
    sql = "SELECT orders.internal_note FROM orders"
    factory = query_app.state.session_factory
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        user = await session.scalar(select(User).where(User.tenant_id == tenant.id))
        assert user is not None
        query_session = QuerySession(tenant_id=tenant.id, status="active")
        session.add(query_session)
        await session.flush()
        turn = QueryTurn(
            tenant_id=tenant.id,
            session_id=query_session.id,
            turn_index=1,
            question="最近7天订单量",
            status="pending",
        )
        session.add(turn)
        await session.commit()
        ctx = replace(
            _context("最近7天订单量"),
            tenant_id=tenant.id,
            user_id=user.id,
            session_id=query_session.id,
            turn_id=turn.id,
        )

    client = FakeLlmClient({"最近7天订单量": json.dumps({"sql": sql})})
    generator = AgentTurnGenerator(
        Settings(turn_chart_llm_suggestion=False),
        llm_client=client,
        executor_provider=FakeProvider(),
        session_factory=factory,
    )
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == "SMQ-DP-006"

    async with factory() as session:
        rows = list(
            (
                await session.scalars(
                    select(AuditQueryLog)
                    .where(
                        AuditQueryLog.action == "query.sql_forbidden",
                        AuditQueryLog.turn_id == turn.id,
                    )
                    .order_by(AuditQueryLog.created_at)
                )
            ).all()
        )
    assert len(rows) == 3
    detail = rows[0].detail
    assert detail["sql"] == sql
    assert detail["rule"] == "column_not_allowed"
    assert detail["identifiers"] == ["orders.internal_note"]
    assert rows[0].status == "denied"
    assert rows[0].user_id == user.id


async def test_hidden_column_requested_by_model_is_rejected_at_execution_layer() -> None:
    generator, client, provider = _generator(
        {"最近7天订单量": json.dumps({"sql": "SELECT orders.internal_note FROM orders"})}
    )
    events = await _drain(generator, _context("最近7天订单量"))
    _assert_contract(events)
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "SMQ-DP-006"
    assert client.call_count == 3
    assert provider.executor.calls == 0


async def test_usage_is_persisted_to_query_turn(admin_app: Any, query_app: Any) -> None:
    del admin_app
    sql = "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '7 days'"
    generator, _, _ = _generator({"最近7天订单量": json.dumps({"sql": sql})})
    events = await _drain(generator, _context("最近7天订单量"))
    done = events[-1]
    assert isinstance(done, DoneEvent)
    assert done.usage["calls"] == 1
    assert done.usage["roles"]["sql"]["calls"] == 1
    assert done.usage["roles"]["sql"]["input_tokens"] == 11

    factory = query_app.state.session_factory
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        query_session = QuerySession(tenant_id=tenant.id, status="active")
        session.add(query_session)
        await session.flush()
        turn = QueryTurn(
            tenant_id=tenant.id,
            session_id=query_session.id,
            turn_index=1,
            question="最近7天订单量",
            status="pending",
        )
        session.add(turn)
        await session.commit()
        turn_id = turn.id

    await finish_turn(
        factory,
        turn_id,
        status="done",
        usage=done.usage,
        event_names=[event.event_name for event in events],
    )
    async with factory() as session:
        row = await session.get(QueryTurn, turn_id)
        assert row is not None
        assert row.usage == done.usage
        assert row.prompt_tokens == done.usage["input_tokens"]
        assert row.completion_tokens == done.usage["output_tokens"]
        assert row.trace["usage"] == done.usage


def test_app_has_no_vendor_sdk_imports_or_concrete_model_ids() -> None:
    vendor_import = re.compile(
        r"^\s*(?:from|import)\s+"
        r"(openai|anthropic|dashscope|google\.generativeai|cohere|mistralai|"
        r"zhipuai|minimax|moonshot|volcengine)\b",
        re.MULTILINE,
    )
    model_id = re.compile(
        r"\b(gpt-4o|gpt-4|gpt-3\.5|claude-[a-z0-9]|qwen-|deepseek-|gemini-|"
        r"glm-|moonshot-|abab\d)",
        re.IGNORECASE,
    )
    offenders: list[str] = []
    for path in APP_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if vendor_import.search(text) or model_id.search(text):
            offenders.append(str(path.relative_to(APP_DIR)))
    assert offenders == []


@pytest.mark.llm
@pytest.mark.skipif(
    os.environ.get("SMQ_RUN_LLM_TESTS") != "1"
    or not os.environ.get("SMQ_LITELLM_API_BASE")
    or not os.environ.get("SMQ_LITELLM_API_KEY"),
    reason="set SMQ_RUN_LLM_TESTS=1 plus LiteLLM gateway env to run live smoke",
)
@pytest.mark.parametrize("case", GOLDEN_CASES[:3], ids=[case[0] for case in GOLDEN_CASES[:3]])
async def test_live_litellm_gateway_smoke(case: tuple[Any, ...]) -> None:
    question = case[0]
    settings = Settings(
        turn_llm_max_calls=3,
        turn_llm_timeout_seconds=60,
        litellm_api_base=os.environ["SMQ_LITELLM_API_BASE"],
        litellm_api_key=SecretStr(os.environ["SMQ_LITELLM_API_KEY"]),
    )
    generator = AgentTurnGenerator(settings, executor_provider=FakeProvider())
    events = await _drain(generator, _context(question))
    _assert_contract(events)
    assert isinstance(events[-1], (DoneEvent, ErrorEvent))


UNREGISTERED_QUESTIONS = [
    ("最近7天退款率", "metric", None),
    ("最近30天净利润", "metric", None),
    ("按地区看复购率", "metric", None),
    ("各城市的订单量", "dimension", "城市的订单量"),
    ("按会员等级看订单量", "dimension", "会员等级"),
    ("按支付方式统计销售额", "dimension", "支付方式"),
]


@pytest.mark.parametrize(
    ("question", "field", "term"),
    UNREGISTERED_QUESTIONS,
    ids=[case[0] for case in UNREGISTERED_QUESTIONS],
)
async def test_unregistered_metric_or_field_clarifies(
    question: str,
    field: str,
    term: str | None,
) -> None:
    generator, client, provider = _generator({})
    events = await _drain(generator, _context(question))
    _assert_contract(events)
    terminal = events[-1]
    assert isinstance(terminal, ClarifyEvent)
    assert terminal.field == field
    if term is not None:
        intent = next(event for event in events if isinstance(event, IntentEvent))
        assert intent.ambiguity[0]["term"] == term
    assert client.call_count == 0
    assert provider.executor.calls == 0


async def test_toolkit_registers_exactly_five_tools() -> None:
    toolkit = SemanticTools(_snapshot()).build_toolkit()
    schemas = await toolkit.get_tool_schemas()
    names = [schema["function"]["name"] for schema in schemas]
    assert names == [
        "list_tables",
        "get_table_schema",
        "search_metrics",
        "sample_values",
        "explain_metric",
    ]


def test_dialect_guidance_injected_for_doris_only() -> None:
    from app.query.orchestrator import DORIS_SQL_GUIDANCE, _apply_dialect_guidance

    base = "根据语义层生成查询"
    assert _apply_dialect_guidance(base, "pg") == base
    doris = _apply_dialect_guidance(base, "doris")
    assert doris.startswith(base)
    assert DORIS_SQL_GUIDANCE in doris
    assert "LIMIT" in doris
    assert "反引号" in doris
