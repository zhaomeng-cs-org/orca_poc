"""SSE transport for one question-answering turn.

The transport owns ``seq``, terminal enforcement, heartbeats and cancellation;
generators only yield typed payload models.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import suppress
from time import monotonic
from typing import Any, Protocol, cast

from fastapi import Request
from starlette.requests import ClientDisconnect

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.mq.business_events import QUERY_SLOW_THRESHOLD_MS, build_terminal_events
from app.mq.envelope import EventEnvelope
from app.query.generators import TurnContext, TurnGenerator
from app.schemas.query import (
    EVENT_ORDER,
    TERMINAL_EVENTS,
    AcceptedEvent,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    TurnEvent,
)

logger = get_logger(__name__)


class SseProtocolError(RuntimeError):
    """The generator broke the event contract."""


class BusinessEventPublisher(Protocol):
    """Tier B publisher surface; ``DirectEventPublisher`` satisfies it."""

    async def publish(self, envelope: EventEnvelope) -> object: ...


class TurnStateSink(Protocol):
    async def finish(
        self,
        *,
        status: str,
        answer: str | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
        event_names: list[str] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None: ...

    async def cancel(self, *, event_names: list[str]) -> None: ...


def format_event(name: str, data: dict[str, Any]) -> bytes:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {name}\ndata: {body}\n\n".encode()


def format_ping() -> bytes:
    return b"event: ping\n\n"


class SseTurnStream:
    def __init__(
        self,
        *,
        request: Request,
        generator: TurnGenerator,
        context: TurnContext,
        state: TurnStateSink,
        heartbeat_seconds: float,
        turn_timeout_seconds: float,
        terminal_audit_seconds: float,
        event_publisher: BusinessEventPublisher | None = None,
        slow_threshold_ms: float = QUERY_SLOW_THRESHOLD_MS,
    ) -> None:
        self.request = request
        self.generator = generator
        self.context = context
        self.state = state
        self.heartbeat_seconds = max(heartbeat_seconds, 0.001)
        self.turn_timeout_seconds = max(turn_timeout_seconds, 0.001)
        self.terminal_audit_seconds = max(terminal_audit_seconds, 0.0)
        self.event_publisher = event_publisher
        self.slow_threshold_ms = slow_threshold_ms
        self._background: set[asyncio.Task[None]] = set()

    async def stream(self) -> AsyncIterator[bytes]:
        seq = 0
        last_rank = -1
        first = True
        finalized = False
        terminal = False
        event_names: list[str] = []
        started = monotonic()
        iterator = cast(
            AsyncGenerator[TurnEvent, None], self.generator.run(self.context).__aiter__()
        )
        next_task: asyncio.Task[TurnEvent] = asyncio.create_task(anext(iterator))
        disconnect_task: asyncio.Task[bool] = asyncio.create_task(self._wait_disconnect())
        try:
            while True:
                elapsed = monotonic() - started
                remaining = self.turn_timeout_seconds - elapsed
                if remaining <= 0:
                    logger.warning(
                        "sse_turn_timeout",
                        turn_id=str(self.context.turn_id),
                        timeout_seconds=self.turn_timeout_seconds,
                    )
                    timeout_event = ErrorEvent(
                        code=str(ErrorCode.TURN_TIMEOUT),
                        message="Question answering timed out",
                        details={"reason": "timeout"},
                        recoverable=True,
                        suggested_action="retry",
                    )
                    frame = await self._terminal_frame(timeout_event, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break

                done, _ = await asyncio.wait(
                    {next_task, disconnect_task},
                    timeout=min(self.heartbeat_seconds, remaining),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if disconnect_task in done and disconnect_task.result():
                    logger.info(
                        "sse_client_disconnected",
                        turn_id=str(self.context.turn_id),
                        events=len(event_names),
                    )
                    break
                if not done:
                    elapsed = monotonic() - started
                    if elapsed >= self.turn_timeout_seconds:
                        continue
                    yield format_ping()
                    continue

                try:
                    event = next_task.result()
                except StopAsyncIteration:
                    logger.error(
                        "sse_generator_ended_without_terminal",
                        turn_id=str(self.context.turn_id),
                    )
                    error = ErrorEvent(
                        code=str(ErrorCode.INTERNAL_ERROR),
                        message="Turn generator ended without a terminal event",
                        details={"reason": "missing_terminal"},
                        recoverable=True,
                        suggested_action="retry",
                    )
                    frame = await self._terminal_frame(error, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break
                except AppError as exc:
                    logger.warning(
                        "sse_generator_app_error",
                        turn_id=str(self.context.turn_id),
                        code=str(exc.code),
                    )
                    error = ErrorEvent(
                        code=str(exc.code),
                        message=exc.message,
                        details=exc.details,
                        recoverable=True,
                        suggested_action=None,
                    )
                    frame = await self._terminal_frame(error, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break
                except Exception:
                    logger.exception(
                        "sse_generator_failed",
                        turn_id=str(self.context.turn_id),
                    )
                    error = ErrorEvent(
                        code=str(ErrorCode.INTERNAL_ERROR),
                        message="Turn generation failed",
                        details={},
                        recoverable=True,
                        suggested_action="retry",
                    )
                    frame = await self._terminal_frame(error, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break

                if not isinstance(event, TurnEvent):
                    raise SseProtocolError(
                        f"generator yielded {type(event).__name__}, not a TurnEvent"
                    )
                rank = EVENT_ORDER.get(type(event))
                if rank is None:
                    raise SseProtocolError(f"unknown event type {type(event).__name__}")
                if first and not isinstance(event, AcceptedEvent):
                    logger.error(
                        "sse_protocol_violation",
                        turn_id=str(self.context.turn_id),
                        reason="accepted_not_first",
                    )
                    error = ErrorEvent(
                        code=str(ErrorCode.INTERNAL_ERROR),
                        message="Event sequence must start with accepted",
                        details={"reason": "accepted_not_first"},
                        recoverable=False,
                        suggested_action=None,
                    )
                    frame = await self._terminal_frame(error, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break
                if rank <= last_rank:
                    logger.error(
                        "sse_protocol_violation",
                        turn_id=str(self.context.turn_id),
                        reason="out_of_order",
                        event_name=event.event_name,
                    )
                    error = ErrorEvent(
                        code=str(ErrorCode.INTERNAL_ERROR),
                        message="Event sequence is out of order",
                        details={"reason": "out_of_order"},
                        recoverable=False,
                        suggested_action=None,
                    )
                    frame = await self._terminal_frame(error, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    break
                first = False
                last_rank = rank

                if isinstance(event, TERMINAL_EVENTS):
                    frame = await self._terminal_frame(event, event_names)
                    finalized = True
                    terminal = True
                    yield frame
                    await self._audit_after_terminal(iterator)
                    break

                payload = self._payload(seq, event)
                seq += 1
                event_names.append(event.event_name)
                yield format_event(event.event_name, payload)
                next_task = asyncio.create_task(anext(iterator))
        except asyncio.CancelledError:
            logger.info("sse_stream_cancelled", turn_id=str(self.context.turn_id))
            raise
        except ClientDisconnect:
            logger.info("sse_client_disconnect_exception", turn_id=str(self.context.turn_id))
        finally:
            disconnect_task.cancel()
            with suppress(asyncio.CancelledError):
                await disconnect_task
            if not next_task.done():
                next_task.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_task
            with suppress(Exception):
                await iterator.aclose()
            if not terminal and not finalized:
                # Starlette may cancel this task as soon as the client goes
                # away. Persist the cancellation in a shielded task so the
                # turn never stays "pending" because of that race.
                cancel_task = asyncio.create_task(self.state.cancel(event_names=event_names))
                cancel_task.add_done_callback(self._log_cancel_failure)
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(cancel_task)

    @staticmethod
    def _log_cancel_failure(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "sse_turn_cancel_persist_failed",
                error_type=type(error).__name__,
            )

    def _payload(self, seq: int, event: TurnEvent) -> dict[str, Any]:
        data: dict[str, Any] = {
            "seq": seq,
            "turn_id": str(self.context.turn_id),
        }
        data.update(event.model_dump(mode="json"))
        return data

    async def _terminal_frame(
        self,
        event: TurnEvent,
        event_names: list[str],
    ) -> bytes:
        event_names.append(event.event_name)
        status = "done"
        answer: str | None = None
        latency_ms: int | None = None
        error_code: str | None = None
        error_message: str | None = None
        usage: dict[str, Any] | None = None
        if isinstance(event, DoneEvent):
            latency_ms = event.latency_ms
            usage = event.usage
        elif isinstance(event, ErrorEvent):
            status = "error"
            error_code = event.code
            error_message = event.message
        elif isinstance(event, ClarifyEvent):
            status = "clarify"
            answer = event.question
        try:
            await self.state.finish(
                status=status,
                answer=answer,
                latency_ms=latency_ms,
                error_code=error_code,
                event_names=event_names,
                usage=usage,
            )
        except Exception:
            logger.exception(
                "sse_turn_finish_persist_failed",
                turn_id=str(self.context.turn_id),
            )
        frame = format_event(event.event_name, self._payload(len(event_names) - 1, event))
        # Tier B send is scheduled, never awaited: the frame above goes to the
        # client first, and a dead broker cannot hold the stream open.
        self._schedule_terminal_events(
            status=status,
            latency_ms=latency_ms,
            error_code=error_code,
            error_message=error_message,
            usage=usage,
        )
        return frame

    def _schedule_terminal_events(
        self,
        *,
        status: str,
        latency_ms: int | None,
        error_code: str | None,
        error_message: str | None,
        usage: dict[str, Any] | None,
    ) -> None:
        if self.event_publisher is None:
            return
        events = build_terminal_events(
            self.context,
            status=status,
            latency_ms=latency_ms,
            error_code=error_code,
            error_message=error_message,
            usage=usage,
            slow_threshold_ms=self.slow_threshold_ms,
        )
        if not events:
            return
        task = asyncio.create_task(self._publish_terminal_events(events))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _publish_terminal_events(self, events: list[EventEnvelope]) -> None:
        assert self.event_publisher is not None
        for envelope in events:
            try:
                await self.event_publisher.publish(envelope)
            except Exception:
                # The publisher already retries and counts drops; anything that
                # escapes here is logged, never re-raised into the stream.
                logger.exception(
                    "sse_business_event_publish_failed",
                    turn_id=str(self.context.turn_id),
                    event_type=envelope.event_type,
                )

    async def _audit_after_terminal(self, iterator: AsyncGenerator[TurnEvent, None]) -> None:
        if self.terminal_audit_seconds <= 0:
            return
        task: asyncio.Task[TurnEvent] = asyncio.create_task(anext(iterator))
        done, _ = await asyncio.wait({task}, timeout=self.terminal_audit_seconds)
        if not done:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            return
        try:
            extra = task.result()
        except StopAsyncIteration:
            return
        except Exception:
            logger.exception(
                "sse_generator_failed_after_terminal",
                turn_id=str(self.context.turn_id),
            )
            raise SseProtocolError("generator failed after its terminal event") from None
        logger.error(
            "sse_generator_yielded_after_terminal",
            turn_id=str(self.context.turn_id),
            extra_event=getattr(extra, "event_name", type(extra).__name__),
        )
        raise SseProtocolError("generator yielded an event after its terminal event")

    async def _wait_disconnect(self) -> bool:
        while True:
            if await self.request.is_disconnected():
                return True
            await asyncio.sleep(0.02)


__all__ = [
    "BusinessEventPublisher",
    "SseProtocolError",
    "SseTurnStream",
    "TurnStateSink",
    "format_event",
    "format_ping",
]
