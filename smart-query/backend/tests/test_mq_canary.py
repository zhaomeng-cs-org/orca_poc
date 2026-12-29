"""Unit tests for the canary heartbeat and tracker (no broker)."""

from __future__ import annotations

from typing import Any

from app.mq.canary import (
    CANARY_EVENT_TYPE,
    CANARY_TENANT_ID,
    CanaryConfig,
    CanaryHeartbeat,
    CanaryTracker,
)
from app.mq.envelope import EventEnvelope


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_heartbeat_sends_one_canary_per_topic() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    sent: list[tuple[str, EventEnvelope]] = []

    heartbeat = CanaryHeartbeat(
        lambda topic, envelope: sent.append((topic, envelope)),
        ["topic-a", "topic-b"],
        tracker,
        config=CanaryConfig(interval_seconds=60, timeout_seconds=180),
    )
    assert heartbeat.send_once() == 2

    assert [topic for topic, _ in sent] == ["topic-a", "topic-b"]
    assert {envelope.event_type for _, envelope in sent} == {CANARY_EVENT_TYPE}
    assert {envelope.tenant_id for _, envelope in sent} == {CANARY_TENANT_ID}
    snapshot = tracker.snapshot()
    assert snapshot["sent"] == 2
    assert snapshot["received"] == 0
    assert snapshot["last_send_error"] is None


def test_heartbeat_records_send_failure_and_keeps_other_topics() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    attempts: list[str] = []

    def publish(topic: str, envelope: EventEnvelope) -> None:
        attempts.append(topic)
        if topic == "bad-topic":
            raise RuntimeError("broker down")

    heartbeat = CanaryHeartbeat(publish, ["bad-topic", "good-topic"], tracker)
    assert heartbeat.send_once() == 1

    assert attempts == ["bad-topic", "good-topic"]
    snapshot = tracker.snapshot()
    assert snapshot["sent"] == 1
    assert snapshot["send_failures"] == 1
    assert "broker down" in snapshot["last_send_error"]


def test_heartbeat_requires_a_topic() -> None:
    tracker = CanaryTracker()
    try:
        CanaryHeartbeat(lambda topic, envelope: None, [], tracker)
    except ValueError as exc:
        assert "topic" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("empty topic list must be rejected")


def test_tracker_is_not_stalled_before_the_first_send() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    clock.advance(10_000)
    # A sender that never ran cannot testify about the consumer.
    assert tracker.is_stalled(180) is False
    assert tracker.snapshot()["sender_stalled"] is False


def test_tracker_stall_requires_recent_send_and_long_silence() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    tracker.mark_sent(None)
    clock.advance(120)
    assert tracker.is_stalled(180) is False
    clock.advance(61)  # 181 s of silence, last send 181 s ago
    assert tracker.is_stalled(180) is False  # sender itself is stale now
    tracker.mark_sent(None)  # heartbeat still running
    assert tracker.is_stalled(180) is True


def test_tracker_does_not_judge_the_consumer_while_sends_fail() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    tracker.mark_sent(None)  # one canary made it out, then the producer broke
    for _ in range(6):
        clock.advance(60)
        tracker.mark_sent("AioRpcError: UNAVAILABLE")

    snapshot = tracker.snapshot(timeout_seconds=180)
    assert snapshot["send_failures"] == 6
    assert snapshot["last_send_error"] is not None
    assert snapshot["sender_stalled"] is True
    # No successful canary within the window: silence proves nothing.
    assert tracker.is_stalled(180) is False


def test_tracker_receipt_and_rebuild_restart_the_window() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    tracker.mark_sent(None)
    clock.advance(170)
    tracker.mark_received()
    tracker.mark_sent(None)
    clock.advance(170)
    assert tracker.is_stalled(180) is False  # received 170 s ago
    clock.advance(11)
    tracker.mark_sent(None)
    assert tracker.is_stalled(180) is True

    tracker.mark_rebuild()
    assert tracker.is_stalled(180) is False
    assert tracker.snapshot()["silence_seconds"] == 0.0


def test_tracker_snapshot_reports_ages_not_timestamps() -> None:
    clock = FakeClock()
    tracker = CanaryTracker(clock=clock)
    tracker.mark_sent(None)
    clock.advance(30)
    tracker.mark_received()
    clock.advance(5)
    snapshot: dict[str, Any] = tracker.snapshot(timeout_seconds=180)
    assert snapshot["silence_seconds"] == 5.0
    assert snapshot["send_age_seconds"] == 35.0
    assert snapshot["sender_stalled"] is False
