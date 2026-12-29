"""Live RocketMQ 5.x gRPC spike tests.

Opt in with ``--run-mq`` (or ``SMQ_MQ_TESTS=1``) after starting the MQ stack::

    COMPOSE_PROJECT_NAME=smq podman compose -f deploy/docker-compose.yml \\
        -f deploy/docker-compose.mq.yml up -d
    cd backend && uv sync --extra mq
    uv run pytest tests/test_mq_spike.py --run-mq -v

The tests talk gRPC to the proxy (``SMQ_MQ_ENDPOINTS``, default
``127.0.0.1:8081``) and use ``podman``/``docker exec`` only to pre-create
topics and tune the retry group, mirroring what the compose ``mqinit`` service
does for the manual spike.
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator

import pytest
from app.mq.config import MqClientConfig
from app.mq.consumer import PullEventConsumer, PushEventConsumer
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope
from app.mq.producer import RocketMqProducer

pytest.importorskip("rocketmq.v5.client", reason="install the mq extra")

pytestmark = pytest.mark.mq

ENDPOINTS = os.environ.get("SMQ_MQ_ENDPOINTS", "127.0.0.1:8081")
RUN_ID = uuid.uuid4().hex[:8]
TOPIC_CONSUME = f"smq-spike-ci-consume-{RUN_ID}"
TOPIC_PULL = f"smq-spike-ci-pull-{RUN_ID}"
TOPIC_RETRY = f"smq-spike-ci-retry-{RUN_ID}"
TOPIC_DLQ = f"smq-spike-ci-dlq-{RUN_ID}"
TOPIC_IDEMPOTENT = f"smq-spike-ci-idem-{RUN_ID}"
GROUP_RETRY = f"smq-spike-ci-retry-{RUN_ID}"
GROUP_DLQ = f"smq-spike-ci-dlq-{RUN_ID}"
REDIS_URL = os.environ.get(
    "SMQ_TEST_REDIS_URL", os.environ.get("SMQ_REDIS_URL", "redis://localhost:6380/15")
)
BROKER_CONTAINER = os.environ.get("SMQ_MQ_BROKER_CONTAINER", "smq-mqbroker")
PROXY_CONTAINER = os.environ.get("SMQ_MQ_PROXY_CONTAINER", "smq-mqproxy")


def _endpoint() -> tuple[str, int]:
    host, _, port = ENDPOINTS.rpartition(":")
    return host, int(port)


def _tcp_open(timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection(_endpoint(), timeout=timeout):
            return True
    except OSError:
        return False


def _find_engine(container: str) -> str:
    for engine in ("podman", "docker"):
        try:
            result = subprocess.run(
                [engine, "inspect", container],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return engine
    pytest.skip(f"cannot find container {container} via podman/docker")


def _exec_in(container: str, script: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    engine = _find_engine(container)
    return subprocess.run(
        [engine, "exec", container, "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _mqadmin(*args: str, timeout: int = 60) -> str:
    script = "cd /home/rocketmq/rocketmq-*/bin && ./mqadmin " + " ".join(args)
    result = _exec_in(BROKER_CONTAINER, script, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(f"mqadmin failed: {result.stderr[-800:]}")
    return result.stdout


def _create_topic(topic: str) -> None:
    try:
        _mqadmin(
            "updateTopic",
            "-n",
            "mqnamesrv:9876",
            "-c",
            "DefaultCluster",
            "-t",
            topic,
            "-r",
            "2",
            "-w",
            "2",
        )
    except AssertionError as exc:  # topic may already exist
        if "already exists" not in str(exc):
            raise


def _configure_retry_group(group: str) -> None:
    _mqadmin(
        "updateSubGroup",
        "-n",
        "mqnamesrv:9876",
        "-c",
        "DefaultCluster",
        "-g",
        group,
        "-r",
        "1",
        "-p",
        '\'{"type":"CUSTOMIZED","customizedRetryPolicy":{"next":[1000]}}\'',
    )


def _restart_proxy() -> None:
    engine = _find_engine(PROXY_CONTAINER)
    subprocess.run(
        [engine, "restart", PROXY_CONTAINER],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    deadline = time.time() + 90
    while time.time() < deadline:
        if _tcp_open():
            time.sleep(3)  # let the proxy finish booting behind the open port
            return
        time.sleep(1)
    pytest.skip("proxy did not come back after restart")


def _wait_until(predicate: Callable[[], bool], timeout: float, interval: float = 1.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@pytest.fixture(scope="module", autouse=True)
def _mq_stack() -> Iterator[None]:
    if not _tcp_open():
        pytest.skip(f"RocketMQ proxy not reachable at {ENDPOINTS}")
    for topic in (TOPIC_CONSUME, TOPIC_PULL, TOPIC_RETRY, TOPIC_DLQ, TOPIC_IDEMPOTENT):
        _create_topic(topic)
    _configure_retry_group(GROUP_RETRY)
    _configure_retry_group(GROUP_DLQ)
    # A proxy that saw a topic before it existed caches the 40402 answer; a
    # restart gives the freshly-created topics a clean route cache.
    _restart_proxy()
    yield


def _config() -> MqClientConfig:
    return MqClientConfig(endpoints=ENDPOINTS)


def _send(topic: str, envelope: EventEnvelope) -> str:
    producer = RocketMqProducer(_config(), (topic,))
    try:
        producer.start()
        return producer.send_event(envelope)
    finally:
        producer.shutdown()


def _consume_until(
    topic: str,
    group: str,
    predicate: Callable[[list[EventEnvelope]], bool],
    *,
    timeout: float = 40.0,
    dedup: RedisDedupStore | None = None,
    on_event: Callable[[EventEnvelope], None] | None = None,
) -> list[EventEnvelope]:
    received: list[EventEnvelope] = []

    def handler(envelope: EventEnvelope) -> None:
        received.append(envelope)
        if on_event is not None:
            on_event(envelope)

    consumer = PushEventConsumer(_config(), group, topic, handler, dedup=dedup)
    try:
        consumer.start()
        _wait_until(lambda: predicate(received), timeout)
    finally:
        consumer.shutdown()
    return received


def test_send_returns_message_id() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-send",
        event_type="spike.send",
        payload={"k": "v"},
    )

    message_id = _send(TOPIC_CONSUME, envelope)

    assert message_id


def test_consume_receives_envelope_and_metadata() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-consume",
        event_type="spike.consume",
        payload={"hello": "world"},
    )
    consumer_group = f"smq-spike-ci-consume-{RUN_ID}"
    _send(TOPIC_CONSUME, envelope)

    received = _consume_until(
        TOPIC_CONSUME,
        consumer_group,
        lambda events: any(e.event_id == envelope.event_id for e in events),
        timeout=40,
    )

    match = next(e for e in received if e.event_id == envelope.event_id)
    assert match.tenant_id == "tenant-consume"
    assert match.event_type == "spike.consume"
    assert match.version == "1"
    assert match.payload == {"hello": "world"}
    assert match.occurred_at == envelope.occurred_at


def test_pull_consumer_receives_and_acks_envelope() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-pull",
        event_type="spike.pull",
        payload={"mode": "pull"},
    )
    received: list[EventEnvelope] = []
    consumer = PullEventConsumer(
        _config(),
        f"smq-spike-ci-pull-{RUN_ID}",
        TOPIC_PULL,
        received.append,
        max_messages=16,
        invisible_seconds=30,
        settings_wait_seconds=6,
    )

    def poll() -> bool:
        consumer.receive_batch()
        return any(e.event_id == envelope.event_id for e in received)

    try:
        consumer.start()  # uploads client settings and waits before first receive
        _send(TOPIC_PULL, envelope)
        assert _wait_until(poll, timeout=40, interval=1), "pull consumer never received"
    finally:
        consumer.close()

    match = next(e for e in received if e.event_id == envelope.event_id)
    assert match.payload == {"mode": "pull"}


def test_retry_redelivers_with_growing_delivery_attempt() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-retry",
        event_type="spike.retry",
        payload={"attempt": 0},
    )
    deliveries: list[tuple[float, int]] = []
    start = time.time()

    def failing(request: EventEnvelope) -> None:
        deliveries.append((round(time.time() - start, 1), request.payload.get("attempt", 0)))
        raise RuntimeError("intentional failure to trigger retry")

    consumer = PushEventConsumer(_config(), GROUP_RETRY, TOPIC_RETRY, failing)
    try:
        consumer.start()
        _send(TOPIC_RETRY, envelope)
        _wait_until(lambda: len(deliveries) >= 2, timeout=80, interval=1)
    finally:
        consumer.shutdown()

    # GROUP_RETRY has retryMaxTimes=1, so the client sees exactly two attempts.
    assert len(deliveries) >= 2, f"expected a redelivery, saw {deliveries}"
    first_at, _ = deliveries[0]
    second_at, attempt = deliveries[1]
    assert attempt == 0  # the payload survives the redelivery unchanged
    assert second_at > first_at


def _dlq_message_count(group: str) -> int:
    output = _mqadmin(
        "topicStatus",
        "-n",
        "mqnamesrv:9876",
        "-t",
        f'"%DLQ%{group}"',
    )
    total = 0
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].startswith("broker"):
            try:
                total += int(parts[3])  # #Max Offset
            except ValueError:
                continue
    return total


def test_dlq_receives_exhausted_message_and_is_consumable() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-dlq",
        event_type="spike.dlq",
        payload={"poison": True},
    )

    def always_fail(request: EventEnvelope) -> None:
        raise RuntimeError("always fail")

    consumer = PushEventConsumer(_config(), GROUP_DLQ, TOPIC_DLQ, always_fail)
    try:
        consumer.start()
        _send(TOPIC_DLQ, envelope)
        # Two attempts ~20s apart, then the message is dead-lettered.
        assert _wait_until(lambda: _dlq_message_count(GROUP_DLQ) > 0, timeout=120, interval=5), (
            "message never reached the DLQ"
        )
    finally:
        consumer.shutdown()

    dlq_topic = f"%DLQ%{GROUP_DLQ}"
    reader_group = f"smq-spike-ci-dlq-reader-{RUN_ID}"
    dead_letters = _consume_until(
        dlq_topic,
        reader_group,
        lambda events: any(e.event_id == envelope.event_id for e in events),
        timeout=40,
    )

    match = next(e for e in dead_letters if e.event_id == envelope.event_id)
    assert match.payload == {"poison": True}


def test_idempotent_consumer_processes_duplicate_once() -> None:
    envelope = EventEnvelope.create(
        tenant_id="tenant-idem",
        event_type="spike.idempotent",
        payload={"once": True},
    )
    calls: list[str] = []
    dedup = RedisDedupStore(REDIS_URL, ttl_seconds=86400)
    dedup.release(envelope.event_id)
    try:
        # Two independent messages, same business event_id.
        _send(TOPIC_IDEMPOTENT, envelope)
        _send(TOPIC_IDEMPOTENT, envelope)
        _consume_until(
            TOPIC_IDEMPOTENT,
            f"smq-spike-ci-idem-{RUN_ID}",
            lambda events: len(calls) >= 2,
            timeout=12,
            dedup=dedup,
            on_event=lambda e: calls.append(e.event_id),
        )
        time.sleep(2)
        claimed = dedup.is_claimed(envelope.event_id)
    finally:
        dedup.release(envelope.event_id)
        dedup.close()

    assert calls == [envelope.event_id], f"handler ran {len(calls)} times"
    assert claimed is True
