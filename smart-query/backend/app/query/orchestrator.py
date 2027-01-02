"""AgentScope/LiteLLM question-answering orchestration.

The pipeline is a deterministic DAG; AgentScope runs the one model role that
produces SQL. Every SQL statement goes through ``execute_guarded_sql`` and at
most two corrective retries may follow a structured validation/execution error.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from string import Template
from typing import Any, cast

from sqlalchemy.exc import TimeoutError as SqlAlchemyTimeoutError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode, SqlExecutionError
from app.core.logging import get_logger
from app.query.agentscope_runtime import AgentScopeRoleRunner
from app.query.charting import (
    ChartSuggester,
    ChartSuggestion,
    finalize_chart,
    rule_chart,
)
from app.query.execution import (
    DatasourceExecutorProvider,
    ExecutorProvider,
    datasource_id_from_snapshot,
)
from app.query.formatting import format_preview
from app.query.generators import TurnContext
from app.query.llm import (
    LiteLlmClient,
    LlmBudgetExceededError,
    LlmClient,
    RecordingLlmClient,
)
from app.query.semantic_tools import SemanticTools, ToolCallBudgetExceededError
from app.schemas.query import (
    AcceptedEvent,
    ChartSpecEvent,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IntentEvent,
    MetricHit,
    RowsPreviewEvent,
    SemanticHitsEvent,
    SqlCheckedEvent,
    SqlDraftEvent,
    TableHit,
    TurnEvent,
)
from app.services.audit import record_audit
from app.services.query_audit import SqlTurnRecorder
from app.sqlguard.execute import SqlExecution, execute_guarded_sql
from app.sqlguard.guard import Dialect, guard_sql

logger = get_logger(__name__)

SQL_PROMPT_CODE = "sql"
FORMAT_PROMPT_CODE = "format"
_UNSET = object()
MAX_SQL_ATTEMPTS = 3
_TIME_RANGE_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"今天|今日", "today"),
    (r"昨天|昨日", "yesterday"),
    (r"最近\s*(\d+)\s*天|近\s*(\d+)\s*天", "last_n_days"),
    (r"最近\s*(\d+)\s*周|近\s*(\d+)\s*周", "last_n_weeks"),
    (r"最近\s*(\d+)\s*个月|近\s*(\d+)\s*个月", "last_n_months"),
    (r"本周|这周", "this_week"),
    (r"上周", "last_week"),
    (r"本月|这个月", "this_month"),
    (r"上个月|上月", "last_month"),
    (r"本季度|这季度", "this_quarter"),
    (r"上季度", "last_quarter"),
    (r"今年|本年", "this_year"),
    (r"去年", "last_year"),
)


class PromptTemplateMissingError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"release snapshot is missing prompt template {code!r}")


@dataclass(slots=True)
class _GuardPrincipal:
    tenant_id: uuid.UUID


@dataclass(slots=True)
class _Intent:
    intent: str
    confidence: float
    ambiguity: list[dict[str, Any]]
    entities: list[dict[str, Any]]
    metrics: list[dict[str, Any]]
    tables: list[dict[str, Any]]
    columns: list[dict[str, Any]]
    time_range: str | None
    question: str
    clarify: bool = False


@dataclass(slots=True)
class _Plan:
    metrics: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)
    time_range: str | None = None
    time_column: str | None = None
    group_by_time: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "metrics": self.metrics,
            "tables": self.tables,
            "dimensions": self.dimensions,
            "time_range": self.time_range,
            "time_column": self.time_column,
            "group_by_time": self.group_by_time,
        }


@dataclass(frozen=True, slots=True)
class _SqlCandidate:
    sql: str
    note: str | None = None


@dataclass(slots=True)
class _EffectiveSql:
    candidate: _SqlCandidate
    guarded_sql: str
    applied_policies: list[dict[str, Any]]
    warnings: list[str]
    execution: SqlExecution


class AgentTurnGenerator:
    """Real TurnGenerator: AgentScope SQL role + guarded execution."""

    def __init__(
        self,
        settings: Settings,
        *,
        llm_client: LlmClient | None = None,
        executor_provider: ExecutorProvider | None = None,
        session_factory: Any = None,
        chart_suggester: ChartSuggester | object | None = _UNSET,
    ) -> None:
        self.settings = settings
        self._chart_suggester_override = chart_suggester
        self.session_factory = session_factory
        self.llm_client = llm_client or LiteLlmClient(
            api_base=settings.litellm_api_base,
            api_key=(
                settings.litellm_api_key.get_secret_value()
                if settings.litellm_api_key is not None
                else None
            ),
            timeout=settings.turn_llm_timeout_seconds,
        )
        if executor_provider is not None:
            self.executor_provider = executor_provider
        elif session_factory is not None:
            self.executor_provider = DatasourceExecutorProvider(session_factory, settings)
        else:
            raise ValueError("AgentTurnGenerator needs an executor provider or session factory")

    async def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
        started = time.monotonic()
        yield AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0))
        budget = max(1, int(self.settings.turn_llm_max_calls))
        recorder = self._recorder(ctx)
        recorder_inner = RecordingLlmClient(self.llm_client, budget)
        runner = AgentScopeRoleRunner(recorder_inner)
        try:
            async with asyncio.timeout(self.settings.turn_llm_timeout_seconds):
                async for event in self._run(ctx, runner, recorder_inner, started, recorder):
                    yield event
        except TimeoutError:
            logger.warning("turn_llm_timeout", turn_id=str(ctx.turn_id))
            await self._record_error(
                recorder,
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Question answering timed out",
                {"reason": "timeout", "timeout_seconds": self.settings.turn_llm_timeout_seconds},
            )
            yield _error(
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Question answering timed out",
                {"reason": "timeout", "timeout_seconds": self.settings.turn_llm_timeout_seconds},
                recoverable=True,
                suggested_action="retry",
            )
        except LlmBudgetExceededError as exc:
            logger.warning("turn_llm_budget_exceeded", turn_id=str(ctx.turn_id), error=str(exc))
            await self._record_error(
                recorder,
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Turn exceeded its model-call budget",
                {"reason": "llm_call_budget_exceeded", "max_calls": budget},
            )
            yield _error(
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Turn exceeded its model-call budget",
                {"reason": "llm_call_budget_exceeded", "max_calls": budget},
                recoverable=False,
            )
        except ToolCallBudgetExceededError as exc:
            logger.warning(
                "turn_tool_budget_exceeded",
                turn_id=str(ctx.turn_id),
                max_calls=exc.max_calls,
            )
            await self._record_error(
                recorder,
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Turn exceeded its tool-call budget",
                {"reason": "tool_call_budget_exceeded", "max_calls": exc.max_calls},
            )
            yield _error(
                ErrorCode.LLM_BUDGET_EXCEEDED,
                "Turn exceeded its tool-call budget",
                {
                    "reason": "tool_call_budget_exceeded",
                    "max_calls": exc.max_calls,
                },
                recoverable=False,
            )
        except PromptTemplateMissingError as exc:
            logger.error(
                "turn_prompt_missing",
                turn_id=str(ctx.turn_id),
                prompt_code=exc.code,
            )
            await self._record_error(
                recorder,
                ErrorCode.INTERNAL_ERROR,
                "Release snapshot is missing a required prompt template",
                {"reason": "prompt_template_missing", "prompt_code": exc.code},
            )
            yield _error(
                ErrorCode.INTERNAL_ERROR,
                "Release snapshot is missing a required prompt template",
                {"reason": "prompt_template_missing", "prompt_code": exc.code},
                recoverable=False,
            )
        except SqlAlchemyTimeoutError:
            logger.warning("turn_db_pool_timeout", turn_id=str(ctx.turn_id))
            await self._record_error(
                recorder,
                ErrorCode.DB_POOL_TIMEOUT,
                "Database connection pool exhausted",
                {"reason": "db_pool_timeout", "retryable": True},
            )
            yield _error(
                ErrorCode.DB_POOL_TIMEOUT,
                "Database connection pool exhausted",
                {"reason": "db_pool_timeout", "retryable": True},
                recoverable=True,
                suggested_action="retry",
            )
        except AppError as exc:
            await self._record_error(recorder, exc.code, exc.message, exc.details)
            yield _error(
                exc.code,
                exc.message,
                exc.details,
                recoverable=False,
            )
        except Exception:
            logger.exception("turn_orchestration_failed", turn_id=str(ctx.turn_id))
            await self._record_error(
                recorder,
                ErrorCode.INTERNAL_ERROR,
                "Question answering failed",
                {"reason": "orchestration_failed"},
            )
            yield _error(
                ErrorCode.INTERNAL_ERROR,
                "Question answering failed",
                {"reason": "orchestration_failed"},
                recoverable=True,
                suggested_action="retry",
            )

    def _recorder(self, ctx: TurnContext) -> SqlTurnRecorder | None:
        if ctx.sql_recorder is not None:
            return cast(SqlTurnRecorder, ctx.sql_recorder)
        if self.session_factory is None:
            return None
        # Direct generator use (no SSE terminal writer): commit outcomes here.
        return SqlTurnRecorder(
            self.session_factory,
            turn_id=ctx.turn_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            release_id=ctx.release_id,
            perm_fp=ctx.perm_fp,
            roles=ctx.roles,
            persist_now=True,
        )

    async def _record_error(
        self,
        recorder: SqlTurnRecorder | None,
        code: ErrorCode,
        message: str,
        details: dict[str, Any],
    ) -> None:
        if recorder is None:
            return
        try:
            await recorder.finish(
                status="failed",
                error_code=str(code),
                error_message=message,
                details={**details, "generator": "agentscope"},
            )
        except Exception:
            logger.exception("turn_sql_record_failed")

    async def _run(
        self,
        ctx: TurnContext,
        runner: AgentScopeRoleRunner,
        recorder_inner: RecordingLlmClient,
        started: float,
        recorder: SqlTurnRecorder | None = None,
    ) -> AsyncIterator[TurnEvent]:
        snapshot = ctx.release_snapshot or {}
        deadline = started + self.settings.turn_llm_timeout_seconds
        prompt = _prompt_template(snapshot, SQL_PROMPT_CODE)
        dialect = _dialect(snapshot)
        datasource_id = datasource_id_from_snapshot(snapshot)
        tools = SemanticTools(snapshot)
        toolkit = tools.build_toolkit(max_calls=self.settings.turn_max_tool_calls)
        chart_suggester = self._chart_suggester(runner, snapshot)
        intent = _parse_intent(tools, ctx)

        yield IntentEvent(
            intent=intent.intent,
            entities=intent.entities,
            confidence=intent.confidence,
            ambiguity=intent.ambiguity,
        )
        if intent.clarify:
            clarify_question = "请补充要查询的指标或业务对象"
            clarify_options = [
                str(item.get("name") or item.get("code")) for item in tools.metrics[:5]
            ]
            clarify_field = str(intent.ambiguity[0].get("field", "metric"))
            if recorder is not None:
                await recorder.finish(
                    status="clarify",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    details={
                        "reason": "clarify",
                        "generator": "agentscope",
                        "intent": intent.intent,
                        "ambiguity": intent.ambiguity,
                        "entities": intent.entities,
                        "metrics": [str(item.get("code")) for item in intent.metrics],
                        "tables": [str(item.get("table_name")) for item in intent.tables],
                        "clarify_question": clarify_question,
                        "options": clarify_options,
                        "field": clarify_field,
                    },
                )
            yield ClarifyEvent(
                question=clarify_question,
                options=clarify_options,
                field=clarify_field,
            )
            return

        yield SemanticHitsEvent(
            tables=[
                TableHit(id=str(item.get("id")), name=str(item.get("table_name")))
                for item in intent.tables
            ],
            metrics=[
                MetricHit(code=str(item.get("code")), name=str(item.get("name")))
                for item in intent.metrics
            ],
            columns=[str(item.get("column_name")) for item in intent.columns],
        )
        plan = _build_plan(intent, tools)
        rendered_prompt = _render_prompt(
            prompt,
            _base_variables(ctx, intent, plan, tools),
        )
        rendered_prompt = _apply_dialect_guidance(rendered_prompt, dialect)

        last_error: AppError | None = None
        last_was_execution = False
        for attempt in range(MAX_SQL_ATTEMPTS):
            payload: dict[str, Any] = {
                "question": ctx.question,
                "clarification": ctx.clarification,
                "intent": {
                    "entities": intent.entities,
                    "time_range": intent.time_range,
                },
                "plan": plan.as_dict(),
                "semantic_context": _semantic_context(tools, intent, plan),
                "history": [
                    {
                        "turn_index": item.turn_index,
                        "question": item.question,
                        "answer": item.answer,
                        "status": item.status,
                    }
                    for item in ctx.history
                ],
                "previous_error": (
                    {
                        "code": str(last_error.code),
                        "message": last_error.message,
                        "details": last_error.details,
                    }
                    if last_error is not None
                    else None
                ),
                "attempt": attempt + 1,
                "max_attempts": MAX_SQL_ATTEMPTS,
            }
            if time.monotonic() >= deadline:
                raise TimeoutError
            raw = await runner.ask(
                "sql",
                system_prompt=rendered_prompt,
                payload=payload,
                toolkit=toolkit,
            )
            if time.monotonic() >= deadline:
                raise TimeoutError
            candidate = _parse_sql_output(raw)
            attempt_started = time.monotonic()
            try:
                guarded = guard_sql(
                    candidate.sql,
                    dialect,
                    snapshot,
                    _GuardPrincipal(ctx.tenant_id),
                )
            except AppError as exc:
                last_error = exc
                last_was_execution = False
                logger.info(
                    "turn_sql_rejected",
                    turn_id=str(ctx.turn_id),
                    attempt=attempt + 1,
                    code=str(exc.code),
                )
                if recorder is not None:
                    await recorder.finish(
                        status="blocked",
                        draft_sql=candidate.sql,
                        dialect=dialect,
                        datasource_id=datasource_id,
                        duration_ms=int((time.monotonic() - attempt_started) * 1000),
                        error_code=str(exc.code),
                        error_message=exc.message,
                        details={
                            "reason": exc.details.get("reason"),
                            "rule": exc.details.get("rule"),
                            "location": exc.details.get("location"),
                            "identifiers": (
                                [str(exc.details["location"])]
                                if exc.details.get("location")
                                else []
                            ),
                            "attempt": attempt + 1,
                            "generator": "agentscope",
                        },
                    )
                if exc.code == ErrorCode.SQL_FORBIDDEN:
                    await self._audit_forbidden(ctx, candidate.sql, exc, attempt + 1)
                continue

            executor = None
            exec_started = time.monotonic()
            try:
                if recorder is not None:
                    # Persist before the adapter is touched: a crash mid-query
                    # still leaves the statement that was about to run.
                    await recorder.prepare(
                        draft_sql=candidate.sql,
                        rewritten_sql=guarded.sql,
                        dialect=dialect,
                        datasource_id=datasource_id,
                        attempt=attempt + 1,
                    )
                executor = await self.executor_provider.open(snapshot)
                execution = await execute_guarded_sql(
                    snapshot,
                    _GuardPrincipal(ctx.tenant_id),
                    candidate.sql,
                    dialect,
                    executor=executor,
                    statement_timeout_seconds=self.settings.datasource_command_timeout_seconds,
                )
            except AppError as exc:
                last_error = exc
                last_was_execution = True
                logger.info(
                    "turn_sql_execution_failed",
                    turn_id=str(ctx.turn_id),
                    attempt=attempt + 1,
                    code=str(exc.code),
                )
                if recorder is not None:
                    await recorder.finish(
                        status="failed",
                        duration_ms=int((time.monotonic() - exec_started) * 1000),
                        error_code=str(exc.code),
                        error_message=exc.message,
                        details={
                            "reason": exc.details.get("reason") or "execution_failed",
                            "attempt": attempt + 1,
                            "generator": "agentscope",
                        },
                    )
                if exc.code == ErrorCode.SQL_FORBIDDEN:
                    await self._audit_forbidden(ctx, candidate.sql, exc, attempt + 1)
                continue
            except Exception as exc:
                if isinstance(exc, SqlAlchemyTimeoutError):
                    # Capacity pressure surfaces as SMQ-SYS-001, not a query
                    # failure the model should retry.
                    raise
                last_error = SqlExecutionError(
                    "SQL execution failed",
                    details={"reason": "execution_failed"},
                )
                last_was_execution = True
                logger.exception(
                    "turn_sql_execution_failed",
                    turn_id=str(ctx.turn_id),
                    attempt=attempt + 1,
                )
                if recorder is not None:
                    await recorder.finish(
                        status="failed",
                        duration_ms=int((time.monotonic() - exec_started) * 1000),
                        error_code=str(last_error.code),
                        error_message=last_error.message,
                        details={
                            "reason": last_error.details.get("reason"),
                            "attempt": attempt + 1,
                            "generator": "agentscope",
                        },
                    )
                continue
            finally:
                if executor is not None:
                    await self.executor_provider.close(executor)

            effective = _EffectiveSql(
                candidate=candidate,
                guarded_sql=execution.sql or guarded.sql,
                applied_policies=list(execution.applied_policies),
                warnings=list(execution.warnings),
                execution=execution,
            )
            if recorder is not None:
                await recorder.finish(
                    status="ok",
                    rewritten_sql=effective.guarded_sql,
                    duration_ms=int((time.monotonic() - exec_started) * 1000),
                    row_count=execution.row_count,
                    details={
                        "reason": "executed",
                        "attempt": attempt + 1,
                        "applied_policies": effective.applied_policies,
                        "metrics": [str(item.get("code")) for item in intent.metrics],
                        "tables": [str(item.get("table_name")) for item in intent.tables],
                        "generator": "agentscope",
                    },
                )
            for event in await self._success_events(
                ctx,
                effective,
                recorder_inner,
                chart_suggester,
                started,
            ):
                yield event
            return

        if last_error is None:
            last_error = SqlExecutionError(
                "No SQL was produced",
                details={"reason": "sql_generation_failed"},
            )
        code = ErrorCode.SQL_EXECUTION_FAILED if last_was_execution else ErrorCode(last_error.code)
        if recorder is not None:
            blocked = not last_was_execution and last_error.code in {
                ErrorCode.SQL_FORBIDDEN,
                ErrorCode.SQL_VALIDATION_FAILED,
            }
            await recorder.finish(
                status="blocked" if blocked else "failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                error_code=str(last_error.code),
                error_message=last_error.message,
                details={
                    "reason": last_error.details.get("reason")
                    or ("execution_failed" if last_was_execution else "sql_generation_failed"),
                    "rule": last_error.details.get("rule"),
                    "location": last_error.details.get("location"),
                    "attempts": MAX_SQL_ATTEMPTS,
                    "metrics": [str(item.get("code")) for item in intent.metrics],
                    "tables": [str(item.get("table_name")) for item in intent.tables],
                    "generator": "agentscope",
                },
            )
        yield _error(
            code,
            last_error.message,
            last_error.details,
            recoverable=False,
        )

    async def _audit_forbidden(
        self,
        ctx: TurnContext,
        sql: str,
        exc: AppError,
        attempt: int,
    ) -> None:
        """Warn and persist a DP-006 rejection with the SQL and identifier."""

        rule = exc.details.get("rule")
        location = exc.details.get("location")
        identifiers = [str(location)] if location else []
        logger.warning(
            "turn_sql_forbidden",
            turn_id=str(ctx.turn_id),
            attempt=attempt,
            sql=sql,
            rule=rule,
            identifiers=identifiers,
        )
        if self.session_factory is None:
            return
        detail: dict[str, Any] = {
            "sql": sql,
            "rule": rule,
            "identifiers": identifiers,
            "message": exc.message,
            "attempt": attempt,
            "code": str(exc.code),
        }
        try:
            async with self.session_factory() as session:
                record_audit(
                    session,
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    action="query.sql_forbidden",
                    status="denied",
                    resource_type="sql",
                    resource_id=str(ctx.turn_id),
                    detail=detail,
                )
                await session.commit()
        except Exception:
            logger.exception(
                "turn_sql_forbidden_audit_failed",
                turn_id=str(ctx.turn_id),
            )

    def _chart_suggester(
        self,
        runner: AgentScopeRoleRunner,
        snapshot: dict[str, Any],
    ) -> ChartSuggester | None:
        override = self._chart_suggester_override
        if override is not _UNSET:
            return override  # type: ignore[return-value]
        if not self.settings.turn_chart_llm_suggestion:
            return None
        prompt = _optional_prompt(snapshot, FORMAT_PROMPT_CODE)
        if prompt is None:
            return None
        return LlmChartSuggester(runner, prompt)

    async def _success_events(
        self,
        ctx: TurnContext,
        effective: _EffectiveSql,
        recorder: RecordingLlmClient,
        chart_suggester: ChartSuggester | None,
        started: float,
    ) -> list[TurnEvent]:
        execution = effective.execution
        dialect = _dialect(ctx.release_snapshot or {})
        columns, rows, row_count, truncated = format_preview(execution)

        suggestion: ChartSuggestion | None = None
        rule = rule_chart(columns, rows, ctx.question)
        if (
            chart_suggester is not None
            and rule.chart_type == "table"
            and len(recorder.calls) < recorder.max_calls
        ):
            try:
                suggestion = await chart_suggester.suggest(
                    question=ctx.question,
                    rule_reason=rule.reason,
                    columns=columns,
                    rows=rows,
                )
            except Exception:
                logger.warning(
                    "chart_suggestion_failed",
                    turn_id=str(ctx.turn_id),
                    exc_info=True,
                )
        chart = finalize_chart(columns, rows, ctx.question, suggestion)
        if suggestion is not None and "rejected" in chart.reason:
            logger.warning(
                "chart_suggestion_rejected",
                turn_id=str(ctx.turn_id),
                chart_type=suggestion.chart_type,
                x=suggestion.x,
                y=suggestion.y,
                reason=chart.reason,
            )
        return [
            SqlDraftEvent(sql=effective.candidate.sql, dialect=dialect),
            SqlCheckedEvent(
                sql_rewritten=effective.guarded_sql,
                applied_policies=effective.applied_policies,
                warnings=effective.warnings,
            ),
            RowsPreviewEvent(
                columns=columns,
                rows=rows,
                row_count=row_count,
                truncated=truncated,
            ),
            ChartSpecEvent(
                chart_type=chart.chart_type,
                x=chart.x,
                y=chart.y,
                series=chart.series,
                reason=chart.reason,
            ),
            DoneEvent(
                latency_ms=int((time.monotonic() - started) * 1000),
                usage=recorder.usage(),
            ),
        ]


def _parse_intent(tools: SemanticTools, ctx: TurnContext) -> _Intent:
    question = ctx.question
    if ctx.clarification:
        question = f"{question} {ctx.clarification}"
    lowered = question.lower()
    unknown_dimension = _unregistered_dimension(question, tools)
    metric_hits = [
        metric
        for metric in tools.metrics
        if any(
            term and term.lower() in lowered
            for term in [
                str(metric.get("code", "")),
                str(metric.get("name", "")),
                *[str(item) for item in metric.get("synonyms") or []],
            ]
        )
    ]
    table_hits = [
        table
        for table in tools.tables
        if any(
            term and term.lower() in lowered
            for term in [
                str(table.get("table_name", "")),
                str(table.get("business_name", "")),
            ]
        )
    ]
    column_hits = [
        column
        for column in tools.columns
        if any(
            term and term.lower() in lowered
            for term in [
                str(column.get("column_name", "")),
                str(column.get("business_name", "")),
                *[str(item) for item in column.get("synonyms") or []],
            ]
        )
    ]
    seen_tables = {str(item.get("table_name")) for item in table_hits}
    for column in column_hits:
        table = tools.table_by_id.get(str(column.get("table_id")))
        if table is not None and str(table.get("table_name")) not in seen_tables:
            table_hits.append(table)
            seen_tables.add(str(table.get("table_name")))
    time_range = _time_range(question)
    entities: list[dict[str, Any]] = [
        {"type": "metric", "code": str(item.get("code"))} for item in metric_hits
    ]
    entities.extend({"type": "table", "name": str(item.get("table_name"))} for item in table_hits)
    entities.extend(
        {"type": "column", "name": str(item.get("column_name"))} for item in column_hits
    )
    if unknown_dimension is not None and metric_hits:
        return _Intent(
            intent="clarify",
            confidence=0.35,
            ambiguity=[
                {
                    "field": "dimension",
                    "reason": "unregistered_field",
                    "term": unknown_dimension,
                }
            ],
            entities=entities,
            metrics=metric_hits,
            tables=table_hits,
            columns=column_hits,
            time_range=time_range,
            question=question,
            clarify=True,
        )
    if not metric_hits:
        return _Intent(
            intent="clarify",
            confidence=0.3,
            ambiguity=[{"field": "metric", "reason": "no_registered_metric"}],
            entities=entities,
            metrics=[],
            tables=table_hits,
            columns=column_hits,
            time_range=time_range,
            question=question,
            clarify=True,
        )
    return _Intent(
        intent="query",
        confidence=0.92,
        ambiguity=[],
        entities=entities,
        metrics=metric_hits,
        tables=table_hits,
        columns=column_hits,
        time_range=time_range,
        question=question,
    )


def _unregistered_dimension(question: str, tools: SemanticTools) -> str | None:
    """Detect an explicit grouping phrase that no visible column can satisfy."""

    known: set[str] = {"天", "日", "周", "月", "年", "季度", "时间", "趋势", "小时"}
    for column in tools.columns:
        for term in [
            str(column.get("column_name", "")),
            str(column.get("business_name", "")),
            *[str(item) for item in column.get("synonyms") or []],
        ]:
            if term:
                known.add(term.lower())
    candidate_patterns = (
        r"各([\u4e00-\u9fa5A-Za-z]{1,8})",
        r"按([\u4e00-\u9fa5A-Za-z]{1,10}?)(?:统计|汇总|分组|看|分|$)",
    )
    for pattern in candidate_patterns:
        for match in re.finditer(pattern, question):
            phrase = match.group(1).lower()
            if any(term and term in phrase for term in known):
                continue
            if phrase:
                return phrase
    return None


def _build_plan(intent: _Intent, tools: SemanticTools) -> _Plan:
    metric_codes = [str(item.get("code")) for item in intent.metrics]
    time_columns = [
        str(item.get("time_column")) for item in intent.metrics if item.get("time_column")
    ]
    tables = [str(item.get("table_name")) for item in intent.tables]
    for metric in intent.metrics:
        expression = str(metric.get("expression_sql") or "")
        for table in tools.tables:
            name = str(table.get("table_name"))
            if name and re.search(rf"\b{re.escape(name)}\b", expression) and name not in tables:
                tables.append(name)
    excluded = {"created_at", "updated_at", "id"}
    dimensions: list[str] = []
    for column in intent.columns:
        name = str(column.get("column_name"))
        if name not in excluded and name not in dimensions:
            dimensions.append(name)
    grouped_time = bool(re.search(r"每天|每日|按天|趋势|逐日", intent.question))
    return _Plan(
        metrics=metric_codes,
        tables=tables,
        dimensions=dimensions,
        time_range=intent.time_range,
        time_column=time_columns[0] if time_columns else None,
        group_by_time=grouped_time,
    )


def _semantic_context(tools: SemanticTools, intent: _Intent, plan: _Plan) -> dict[str, Any]:
    return {
        "metrics": [tools.explain_metric(str(item.get("code"))) for item in intent.metrics],
        "tables": [tools.get_table_schema(str(item.get("table_name"))) for item in intent.tables],
        "dimensions": plan.dimensions,
        "time_column": plan.time_column,
        "group_by_time": plan.group_by_time,
    }


def _time_range(question: str) -> str | None:
    for pattern, label in _TIME_RANGE_PATTERNS:
        match = re.search(pattern, question)
        if match is None:
            continue
        if label.startswith("last_n_"):
            number = next((group for group in match.groups() if group), None)
            return f"{label}:{number or '7'}"
        return label
    return None


def _base_variables(
    ctx: TurnContext,
    intent: _Intent,
    plan: _Plan,
    tools: SemanticTools,
) -> dict[str, str]:
    return {
        "question": ctx.question,
        "clarification": ctx.clarification or "",
        "intent": json.dumps(
            {"entities": intent.entities, "time_range": intent.time_range},
            ensure_ascii=False,
        ),
        "plan": json.dumps(plan.as_dict(), ensure_ascii=False),
        "semantic_context": json.dumps(_semantic_context(tools, intent, plan), ensure_ascii=False),
        "history": json.dumps(
            [
                {
                    "turn_index": item.turn_index,
                    "question": item.question,
                    "answer": item.answer,
                    "status": item.status,
                }
                for item in ctx.history
            ],
            ensure_ascii=False,
        ),
    }


def _prompt_template(snapshot: dict[str, Any], code: str) -> str:
    prompts = snapshot.get("prompts") or {}
    entry = prompts.get(code)
    content: Any = None
    if isinstance(entry, str):
        content = entry
    elif isinstance(entry, dict):
        content = entry.get("content")
    else:
        content = None
    if not isinstance(content, str) or not content.strip():
        raise PromptTemplateMissingError(code)
    return content


def _optional_prompt(snapshot: dict[str, Any], code: str) -> str | None:
    try:
        return _prompt_template(snapshot, code)
    except PromptTemplateMissingError:
        return None


class LlmChartSuggester:
    """Fallback chart suggestion through the format role; rules still decide."""

    def __init__(self, runner: AgentScopeRoleRunner, system_prompt: str) -> None:
        self.runner = runner
        self.system_prompt = system_prompt

    async def suggest(
        self,
        *,
        question: str,
        rule_reason: str,
        columns: list[Any],
        rows: list[list[Any]],
    ) -> ChartSuggestion | None:
        payload = {
            "question": question,
            "rule_decision": "table",
            "rule_reason": rule_reason,
            "columns": [{"name": column.name, "type": column.type} for column in columns],
            "sample_rows": rows[:10],
            "response_schema": {
                "chart_type": "bar|line|pie|table",
                "x": "dimension column or null",
                "y": "measure column or null",
                "series": ["measure column"],
                "reason": "short explanation",
            },
        }
        raw = await self.runner.ask(
            "format",
            system_prompt=self.system_prompt,
            payload=payload,
        )
        parsed = _parse_json_object(raw)
        if parsed is None:
            return None
        chart_type = parsed.get("chart_type")
        if not isinstance(chart_type, str):
            return None
        x = parsed.get("x")
        y = parsed.get("y")
        series = parsed.get("series")
        reason = parsed.get("reason")
        return ChartSuggestion(
            chart_type=chart_type.strip().lower(),
            x=str(x) if x is not None else None,
            y=str(y) if y is not None else None,
            series=[str(item) for item in series] if isinstance(series, list) else [],
            reason=str(reason) if reason is not None else None,
        )


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _render_prompt(template: str, variables: dict[str, str]) -> str:
    return Template(template).safe_substitute(variables)


DORIS_SQL_GUIDANCE = (
    "Doris 方言生成 SQL 的额外要求：\n"
    "- 表名与列名可用反引号 ` 包裹；保持与语义层数据源一致的库名限定。\n"
    "- 必须带 LIMIT（默认 200，上限 5000），不允许无 LIMIT 的查询。\n"
    "- 优先使用 Doris 支持的函数（如 date_format、datediff、if、regexp_replace），"
    "不要使用 PG 专有函数。\n"
    "- 只生成单条 SELECT；禁止 DDL/DML、多语句和注释注入。\n"
    "- 不得跨库引用，不得访问白名单外的表/列。\n"
)


def _apply_dialect_guidance(prompt: str, dialect: Dialect) -> str:
    """Append dialect-specific SQL-generation guidance for Doris.

    The snapshot SQL prompt is shared with PG; for Doris we add the extra rules
    (backtick quoting, database qualification, mandatory LIMIT, Doris functions,
    single-SELECT, no cross-db / out-of-whitelist access). PG gets no addition.
    """
    if dialect != "doris":
        return prompt
    return prompt.rstrip("\n") + "\n\n" + DORIS_SQL_GUIDANCE


def _dialect(snapshot: dict[str, Any]) -> Dialect:
    values = {
        str(item.get("dialect"))
        for item in snapshot.get("datasources") or []
        if item.get("dialect")
    }
    if values and values <= {"pg", "doris"}:
        return "doris" if "doris" in values else "pg"
    return "pg"


def _parse_sql_output(raw: str) -> _SqlCandidate:
    text = raw.strip()
    fenced = re.match(r"^```(?:json|sql)?\s*(.*?)\s*```$", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            sql = payload.get("sql")
            if isinstance(sql, str) and sql.strip():
                note = payload.get("reason")
                return _SqlCandidate(
                    sql=sql.strip(),
                    note=str(note) if note is not None else None,
                )
    return _SqlCandidate(sql=text)


def _error(
    code: ErrorCode,
    message: str,
    details: dict[str, Any],
    *,
    recoverable: bool,
    suggested_action: str | None = None,
) -> ErrorEvent:
    return ErrorEvent(
        code=str(code),
        message=message,
        details=details,
        recoverable=recoverable,
        suggested_action=suggested_action,
    )


__all__ = ["AgentTurnGenerator", "PromptTemplateMissingError"]
