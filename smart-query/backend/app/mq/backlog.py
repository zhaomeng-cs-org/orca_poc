"""Backlog probe for the consumer watchdog.

The Python gRPC client has no backlog/offset-difference API: ``GetOffset`` and
``QueryOffset`` are unimplemented on the 5.3.2 proxy. The supported way to read
``broker offset - consumer offset`` is the broker's own admin tool, so this
probe runs a configurable command and parses its output::

    mqadmin consumerProgress -n <namesrv> -g <group> -t <topic>

Deployments that cannot expose ``mqadmin`` to the consumer process must run
this probe in a sidecar (or another process with broker CLI access) and keep
``mqadmin`` on ``PATH``; when no probe is configured the watchdog only has the
receive-error fast path and cannot see a silent stall.

The parser accepts both the ``Consume Diff Total: N`` summary and the per-queue
``#Diff`` column, so trimmed-down outputs still work.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import structlog

logger = structlog.get_logger(__name__)

DEFAULT_COMMAND = "mqadmin consumerProgress -n {namesrv} -g {group} -t {topic}"


def parse_consumer_progress(output: str) -> int:
    """Return the total consume diff from ``mqadmin consumerProgress`` output."""
    per_queue: dict[str, int] = {}
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("consume diff total:"):
            try:
                return max(0, int(stripped.split(":", 1)[1].strip()))
            except ValueError:
                continue
        parts = stripped.split()
        # Rows are: topic broker qid brokerOffset consumerOffset diff [...]
        if len(parts) >= 6 and parts[0] != "#Topic":
            queue_key = "|".join(parts[:3])
            try:
                per_queue[queue_key] = max(0, int(parts[5]))
            except ValueError:
                continue
    return max(0, sum(per_queue.values()))


@dataclass
class MqAdminBacklogProbe:
    """Backlog via the broker admin CLI (offset difference).

    ``command`` may be any executable that prints ``mqadmin consumerProgress``
    output; the placeholders ``{namesrv}``, ``{group}`` and ``{topic}`` are
    substituted before ``shlex.split``. Keep it as a single string in config
    (``SMQ_MQ_BACKLOG_COMMAND``).
    """

    group: str
    topic: str
    namesrv: str
    command: str = DEFAULT_COMMAND
    timeout_seconds: float = 5.0
    runner: Callable[[Sequence[str], float], str] | None = None

    def __call__(self) -> int:
        argv = shlex.split(
            self.command.format(namesrv=self.namesrv, group=self.group, topic=self.topic)
        )
        if not argv:
            raise ValueError("backlog probe command is empty")
        if self.runner is not None:
            return parse_consumer_progress(self.runner(argv, self.timeout_seconds))
        # The command is operator configuration (no shell, argv list); it is
        # not user input. S603 is expected here.
        result = subprocess.run(  # noqa: S603
            argv,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"backlog probe failed ({result.returncode}): {result.stderr.strip()[:300]}"
            )
        return parse_consumer_progress(result.stdout)
