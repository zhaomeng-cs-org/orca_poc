"""Unit tests for the pull consumer and the consumer watchdog (no broker)."""

from __future__ import annotations

from typing import Any

import pytest
from app.core import preload as preload_module
from app.core.config import Settings
from app.mq import runtime as runtime_module
from app.mq.canary import CANARY_EVENT_TYPE, CanaryTracker
from app.mq.config import MqClientConfig
from app.mq.consumer import PullEventConsumer
from app.mq.envelope import EventEnvelope
from app.mq.runtime import (
    ConsumerRuntime,
    build_canary_heartbeat,
    build_consumer_watchdog,
)
from app.mq.watchdog import ConsumerWatchdog, MetricsCounters, WatchdogConfig


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeConsumer:
    def __init__(self, name: str, outcomes: list[Any] | None = None) -> None:
        self.name = name
        self.outcomes = list(outcomes or [])
        self.closed = False
        self.group = "g"

    def receive_batch(self) -> int:
        outcome = self.outcomes.pop(0) if self.outcomes else 0
        if isinstance(outcome, Exception):
            raise outcome
        return int(outcome)

    def close(self) -> None:
        self.closed = True


def _config(**overrides: Any) -> WatchdogConfig:
    defaults = {
        "idle_threshold_seconds": 300,
        "poll_interval_seconds": 1,
        "receive_error_threshold": 3,
        "max_rebuild_failures": 3,
        "backlog_threshold": 1,
    }
    defaults.update(overrides)
    return WatchdogConfig(**defaults)


def test_idle_without_backlog_does_not_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(),
        clock=clock,
        wall_clock=clock,
        backlog_probe=lambda: 0,
    )
    watchdog.start()
    clock.advance(600)

    assert watchdog.run_once() is True
    assert len(created) == 1
    assert watchdog.liveness_ok is True


def test_idle_with_backlog_triggers_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(),
        clock=clock,
        wall_clock=clock,
        backlog_probe=lambda: 7,
    )
    watchdog.start()
    clock.advance(301)

    assert watchdog.run_once() is True
    assert len(created) == 2
    assert created[0].closed is True
    snapshot = watchdog.snapshot()
    assert snapshot["rebuilds"] == 1
    assert snapshot["stall_reason"] is None  # cleared by the successful rebuild
    assert snapshot["last_stall_reason"] == "silent"
    assert snapshot["counters"]['mq_consumer_rebuild_total{reason="silent"}'] == 1


def test_consecutive_receive_errors_trigger_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        outcomes = (
            [RuntimeError("50001"), RuntimeError("50001"), RuntimeError("50001")]
            if not created
            else [2]
        )
        consumer = FakeConsumer(f"c{len(created)}", outcomes)
        created.append(consumer)
        return consumer

    watchdog = ConsumerWatchdog(
        factory, config=_config(), clock=clock, wall_clock=clock, backlog_probe=None
    )
    watchdog.start()

    assert watchdog.run_once() is True  # error 1, below threshold
    assert watchdog.snapshot()["rebuilds"] == 0
    watchdog.run_once()  # error 2
    watchdog.run_once()  # error 3 -> rebuild
    assert watchdog.snapshot()["rebuilds"] == 1
    counters = watchdog.snapshot()["counters"]
    assert counters['mq_consumer_stalled_total{reason="receive_error"}'] == 1
    assert counters['mq_consumer_rebuild_total{reason="receive_error"}'] == 1
    assert len(created) == 2
    assert watchdog.liveness_ok is True
    assert watchdog.run_once() is True  # new consumer consumes 2
    assert watchdog.snapshot()["messages_consumed"] == 2


def test_three_consecutive_rebuild_failures_are_fatal_and_call_hook() -> None:
    clock = FakeClock()
    calls: list[int] = []
    created: list[FakeConsumer] = []
    factory_calls = {"n": 0}

    def factory() -> FakeConsumer:
        factory_calls["n"] += 1
        if factory_calls["n"] == 1:
            consumer = FakeConsumer(
                "c0",
                [RuntimeError("down")] * 10,
            )
            created.append(consumer)
            return consumer
        raise RuntimeError("cannot rebuild")

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(receive_error_threshold=1),
        clock=clock,
        wall_clock=clock,
        backlog_probe=None,
        on_fatal=lambda: calls.append(1),
        counters=MetricsCounters(),
    )
    watchdog.start()

    for _ in range(3):
        watchdog.run_once()

    assert watchdog.fatal is True
    assert watchdog.liveness_ok is False
    assert watchdog.snapshot()["rebuild_failures"] == 3
    assert watchdog.snapshot()["counters"]["mq_consumer_rebuild_failures_total"] == 3
    assert watchdog.snapshot()["counters"]["mq_consumer_fatal_total"] == 1
    assert calls == []  # on_fatal fires on run_forever exit, not per failure
    assert watchdog.run_forever() is False
    assert calls == [1]


def test_consumed_messages_reset_idle_and_prevent_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}", [0, 3])
        created.append(consumer)
        return consumer

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(),
        clock=clock,
        wall_clock=clock,
        backlog_probe=lambda: 10,
    )
    watchdog.start()
    clock.advance(200)
    watchdog.run_once()  # empty poll, idle 200 < 300
    clock.advance(50)
    watchdog.run_once()  # consumes, resets last_consume_at
    clock.advance(299)
    watchdog.run_once()  # idle 299, no rebuild

    assert len(created) == 1
    assert watchdog.snapshot()["messages_consumed"] == 3


def test_healthz_fragment_reports_stalled() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        if not created:
            consumer = FakeConsumer("c0", [RuntimeError("boom")])
            created.append(consumer)
            return consumer
        raise RuntimeError("cannot rebuild")

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(receive_error_threshold=1),
        clock=clock,
        wall_clock=clock,
        backlog_probe=None,
        on_fatal=lambda: None,
    )
    watchdog.start()
    watchdog.run_once()  # error threshold 1 -> rebuild fails

    fragment = watchdog.healthz_fragment()
    assert {"status", "live", "last_consume_at", "stalled", "rebuilds"} <= set(fragment)
    assert fragment["status"] == "stalled"
    assert fragment["live"] is False
    assert watchdog.snapshot()["rebuild_failures"] == 1


def test_runtime_builder_is_disabled_without_a_topic() -> None:
    assert build_consumer_watchdog(Settings(mq_consumer_topic="")) is None


def test_runtime_builder_enables_backlog_only_when_command_is_set() -> None:
    without_probe = build_consumer_watchdog(Settings(mq_consumer_topic="smq-events"))
    assert without_probe is not None
    assert without_probe.snapshot()["backlog_probe_enabled"] is False

    with_probe = build_consumer_watchdog(
        Settings(
            mq_consumer_topic="smq-events",
            mq_backlog_command="mqadmin consumerProgress -n {namesrv} -g {group} -t {topic}",
        )
    )
    assert with_probe is not None
    assert with_probe.snapshot()["backlog_probe_enabled"] is True


def test_runtime_builder_wires_canary_tracker_and_heartbeat() -> None:
    settings = Settings(mq_consumer_topic="smq-events")
    watchdog = build_consumer_watchdog(settings)
    assert watchdog is not None
    tracker = watchdog.canary_tracker
    assert tracker is not None
    assert watchdog.snapshot()["canary_enabled"] is True

    heartbeat = build_canary_heartbeat(settings, tracker)
    assert heartbeat is not None
    assert heartbeat.topics == ("smq-events",)

    disabled = build_consumer_watchdog(
        Settings(mq_consumer_topic="smq-events", mq_canary_interval_seconds=0)
    )
    assert disabled is not None
    assert disabled.canary_tracker is None
    assert disabled.snapshot()["canary_enabled"] is False
    assert (
        build_canary_heartbeat(
            Settings(mq_consumer_topic="smq-events", mq_canary_interval_seconds=0),
            CanaryTracker(),
        )
        is None
    )


def test_backlog_probe_failure_is_visible_and_does_not_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    def broken_probe() -> int:
        raise RuntimeError("mqadmin missing")

    watchdog = ConsumerWatchdog(
        factory,
        config=_config(),
        clock=clock,
        wall_clock=clock,
        backlog_probe=broken_probe,
    )
    watchdog.start()
    clock.advance(600)
    watchdog.run_once()

    snapshot = watchdog.snapshot()
    assert len(created) == 1
    assert snapshot["backlog_probe_enabled"] is True
    assert snapshot["backlog_error"] == "mqadmin missing"
    assert watchdog.liveness_ok is True  # probe failure alone is not a stall


class FakeSdkMessage:
    def __init__(self, event_id: str, should_fail: bool = False, event_type: str = "e") -> None:
        self._envelope = EventEnvelope.create(
            event_id=event_id,
            tenant_id="t",
            event_type=event_type,
            payload={"fail": should_fail},
        )
        self.body = self._envelope.body_bytes()
        self.message_id = f"mid-{event_id}"
        self.delivery_attempt = 1


class FakeSdkConsumer:
    def __init__(self, messages: list[FakeSdkMessage]) -> None:
        self.messages = messages
        self.acked: list[str] = []
        self.started = False
        self.shut = False

    def startup(self) -> None:
        self.started = True

    def receive(self, max_message_num: int, invisible_duration: int) -> list[FakeSdkMessage]:
        batch, self.messages = self.messages[:max_message_num], self.messages[max_message_num:]
        return batch

    def ack(self, message: FakeSdkMessage) -> None:
        self.acked.append(message.message_id)

    def shutdown(self) -> None:
        self.shut = True


def test_pull_consumer_acks_success_and_leaves_failures_unacked() -> None:
    sdk = FakeSdkConsumer(
        [FakeSdkMessage("ok-1"), FakeSdkMessage("bad-1", should_fail=True), FakeSdkMessage("ok-2")]
    )
    seen: list[str] = []

    def handler(envelope: EventEnvelope) -> None:
        if envelope.payload.get("fail"):
            raise RuntimeError("handler failed")
        seen.append(envelope.event_id)

    consumer = PullEventConsumer(
        MqClientConfig(),
        "group",
        "topic",
        handler,
        consumer=sdk,
        settings_wait_seconds=0,
        invisible_seconds=30,
    )
    consumer.start()

    assert consumer.receive_batch() == 3
    assert sdk.acked == ["mid-ok-1", "mid-ok-2"]
    assert seen == ["ok-1", "ok-2"]
    consumer.close()
    assert sdk.shut is True


def test_pull_consumer_rejects_too_small_invisible_time() -> None:
    with pytest.raises(ValueError):
        PullEventConsumer(
            MqClientConfig(),
            "group",
            "topic",
            lambda envelope: None,
            consumer=FakeSdkConsumer([]),
            invisible_seconds=5,
        )


class FakeDedup:
    def __init__(self) -> None:
        self.claimed: list[str] = []

    def claim(self, event_id: str) -> bool:
        self.claimed.append(event_id)
        return True

    def release(self, event_id: str) -> None:
        self.claimed.remove(event_id)


def test_pull_consumer_drops_canary_before_dedupe_and_handler() -> None:
    sdk = FakeSdkConsumer(
        [FakeSdkMessage("canary-1", event_type=CANARY_EVENT_TYPE), FakeSdkMessage("business-1")]
    )
    dedup: Any = FakeDedup()
    handled: list[str] = []
    canaries: list[str] = []

    consumer = PullEventConsumer(
        MqClientConfig(),
        "group",
        "topic",
        lambda envelope: handled.append(envelope.event_id),
        dedup=dedup,
        on_canary=lambda envelope: canaries.append(envelope.event_id),
        consumer=sdk,
        settings_wait_seconds=0,
    )
    consumer.start()
    assert consumer.receive_batch() == 2

    assert canaries == ["canary-1"]
    assert handled == ["business-1"]
    # The canary is whitelisted out of dedupe; only the business event claims.
    assert dedup.claimed == ["business-1"]
    assert sdk.acked == ["mid-canary-1", "mid-business-1"]


def test_canary_silence_marks_silent_stall_and_rebuilds_once() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    tracker = CanaryTracker(clock=clock)
    watchdog = ConsumerWatchdog(
        factory,
        config=_config(canary_timeout_seconds=180),
        clock=clock,
        wall_clock=clock,
        backlog_probe=None,
        canary_tracker=tracker,
    )
    watchdog.start()

    # Heartbeat keeps sending every minute but the consumer never sees one.
    for _ in range(4):
        tracker.mark_sent(None)
        clock.advance(60)
    watchdog.run_once()

    snapshot = watchdog.snapshot()
    assert len(created) == 2
    assert snapshot["rebuilds"] == 1
    assert snapshot["stall_reason"] is None  # cleared by the rebuild
    assert snapshot["last_stall_reason"] == "silent"
    assert snapshot["canary_enabled"] is True
    assert snapshot["canary"] is not None
    assert snapshot["counters"]['mq_consumer_stalled_total{reason="silent"}'] == 1
    assert snapshot["counters"]['mq_consumer_rebuild_total{reason="silent"}'] == 1

    # The rebuild restarts the silence window: no immediate rebuild storm.
    tracker.mark_sent(None)
    watchdog.run_once()
    assert watchdog.snapshot()["rebuilds"] == 1


def test_canary_receipt_prevents_silent_stall() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    tracker = CanaryTracker(clock=clock)
    watchdog = ConsumerWatchdog(
        factory,
        config=_config(canary_timeout_seconds=180),
        clock=clock,
        wall_clock=clock,
        canary_tracker=tracker,
    )
    watchdog.start()

    for _ in range(4):
        tracker.mark_sent(None)
        clock.advance(30)
        tracker.mark_received()
        clock.advance(30)
    tracker.mark_sent(None)
    clock.advance(10)
    watchdog.run_once()

    assert len(created) == 1
    assert watchdog.liveness_ok is True


def test_stale_canary_sender_does_not_trigger_a_rebuild() -> None:
    clock = FakeClock()
    created: list[FakeConsumer] = []

    def factory() -> FakeConsumer:
        consumer = FakeConsumer(f"c{len(created)}")
        created.append(consumer)
        return consumer

    tracker = CanaryTracker(clock=clock)
    watchdog = ConsumerWatchdog(
        factory,
        config=_config(canary_timeout_seconds=180),
        clock=clock,
        wall_clock=clock,
        canary_tracker=tracker,
    )
    watchdog.start()
    tracker.mark_sent(None)
    clock.advance(600)  # sender sent once then died; canaries prove nothing

    watchdog.run_once()
    assert len(created) == 1
    assert watchdog.snapshot()["canary"]["sender_stalled"] is True


def test_runtime_preloads_sdk_before_starting_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SDK import must happen on the caller's thread, not the daemons'.

    Importing ``rocketmq`` from the watchdog and canary threads at the same
    time deadlocks the Python 3.12 import machinery (observed against a real
    broker). Rule and rationale:
    ``docs/adr/ADR-0007-background-thread-import-preload.md``.
    """
    order: list[str] = []
    monkeypatch.setattr(
        runtime_module, "preload_background_thread_imports", lambda: order.append("preload")
    )

    class FakeThread:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.name = kwargs.get("name", "fake")

        def start(self) -> None:
            order.append(f"start:{self.name}")

        def join(self, timeout: float | None = None) -> None:
            return None

    monkeypatch.setattr(runtime_module.threading, "Thread", FakeThread)

    class IdleWatchdog:
        def run_forever(self, stop_event: Any) -> bool:
            return True

    runtime = ConsumerRuntime(IdleWatchdog())  # type: ignore[arg-type]
    runtime.start()

    assert order == ["preload", "start:mq-consumer-watchdog"]


def test_preload_list_covers_modules_used_by_background_threads() -> None:
    """ADR-0007: the startup preload list is the contract for background imports."""
    modules = set(preload_module.BACKGROUND_THREAD_MODULES)
    assert {
        "rocketmq",
        "rocketmq.v5.client",
        "rocketmq.v5.consumer.simple",
        "rocketmq.v5.consumer.push",
        "rocketmq.v5.model",
        "rocketmq.v5.producer",
        "redis",
        "passlib.context",
        "passlib.handlers.argon2",
        "argon2",
        "boto3",
        "botocore.config",
        "botocore.exceptions",
    } <= modules


def test_preload_imports_every_listed_module_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    imported: list[str] = []

    def fake_import(name: str) -> object:
        imported.append(name)
        return object()

    monkeypatch.setattr(preload_module.importlib, "import_module", fake_import)
    preload_module.preload_background_thread_imports()

    assert imported == list(preload_module.BACKGROUND_THREAD_MODULES)


def test_preload_tolerates_missing_optional_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mq/boto extras are optional; a missing one must not break startup."""

    def missing(name: str) -> object:
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preload_module.importlib, "import_module", missing)
    preload_module.preload_background_thread_imports()
