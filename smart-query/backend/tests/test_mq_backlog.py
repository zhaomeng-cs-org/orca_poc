"""Backlog probe parsing and command wiring (no broker required)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from app.mq.backlog import MqAdminBacklogProbe, parse_consumer_progress

MQADMIN_OUTPUT = """\
#Topic      #Broker   #QID  #Broker Offset  #Consumer Offset  #Diff
smq-events  broker-a  0     12              5                 7
smq-events  broker-a  1     9               9                 0

Consume TPS: 0.18
Consume Diff Total: 7
Consume Inflight Total: 0
"""


def test_parse_consumer_progress_prefers_total() -> None:
    assert parse_consumer_progress(MQADMIN_OUTPUT) == 7


def test_parse_consumer_progress_sums_queues_without_total() -> None:
    output = "\n".join(line for line in MQADMIN_OUTPUT.splitlines() if "Total" not in line)
    assert parse_consumer_progress(output) == 7


def test_parse_consumer_progress_ignores_garbage() -> None:
    assert parse_consumer_progress("") == 0
    assert parse_consumer_progress("No topic route info in name server") == 0


def test_probe_substitutes_placeholders_and_parses() -> None:
    seen: list[list[str]] = []

    def runner(argv: Sequence[str], timeout: float) -> str:
        seen.append(list(argv))
        assert timeout == 2.5
        return MQADMIN_OUTPUT

    probe = MqAdminBacklogProbe(
        group="smq-event-consumer",
        topic="smq-events",
        namesrv="mqnamesrv:9876",
        command="mqadmin consumerProgress -n {namesrv} -g {group} -t {topic}",
        timeout_seconds=2.5,
        runner=runner,
    )

    assert probe() == 7
    assert seen == [
        [
            "mqadmin",
            "consumerProgress",
            "-n",
            "mqnamesrv:9876",
            "-g",
            "smq-event-consumer",
            "-t",
            "smq-events",
        ]
    ]


def test_probe_rejects_empty_command() -> None:
    probe = MqAdminBacklogProbe(
        group="g", topic="t", namesrv="n", command="  ", runner=lambda argv, timeout: ""
    )
    with pytest.raises(ValueError):
        probe()
