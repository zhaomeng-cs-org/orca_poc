"""Unit tests for the pull consumer and the consumer watchdog (no broker)."""

from __future__ import annotations

from typing import Any

import pytest
from app.core.config import Settings
from app.mq.config import MqClientConfig
from app.mq.consumer import PullEventConsumer
from app.mq.envelope import EventEnvelope
from app.mq.runtime import build_consumer_watchdog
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
    assert snapshot["counters"]["mq_consumer_rebuild_total"] == 1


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
    def __init__(self, event_id: str, should_fail: bool = False) -> None:
        self._envelope = EventEnvelope.create(
            event_id=event_id, tenant_id="t", event_type="e", payload={"fail": should_fail}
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
