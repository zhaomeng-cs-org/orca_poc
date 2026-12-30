"""Explicit imports for third-party modules first used by background threads.

Rule (ADR-0007, ``docs/adr/ADR-0007-background-thread-import-preload.md``):
**any third-party module whose first import can happen inside a background
thread must be imported at the startup entry instead.** Python 3.12's
per-module import lock plus circular package imports can deadlock when two
threads enter the same import graph at once: the M3 broker verification hit
``_DeadlockError`` because the ``mq-consumer-watchdog`` and
``mq-canary-heartbeat`` threads both triggered ``rocketmq``'s circular
``__init__`` and the consumer thread died at startup.

``BACKGROUND_THREAD_MODULES`` enumerates the modules by actual call sites:

* ``rocketmq.*`` — the watchdog thread builds a ``PullEventConsumer``
  (``app/mq/consumer.py``), the canary thread starts a ``RocketMqProducer``
  (``app/mq/producer.py``), and Tier B publishing / the outbox relay call
  ``send_event`` through ``asyncio.to_thread`` (``app/mq/publisher.py``,
  ``app/outbox/relay.py``).
* ``redis`` — ``RedisDedupStore`` uses the synchronous client from the
  watchdog thread (``app/mq/dedup.py``).
* ``passlib`` / ``argon2`` — password verification runs in
  ``asyncio.to_thread`` (``app/services/auth.py``); passlib loads its argon2
  handler, and therefore the ``argon2`` package, lazily on first verify.
* ``boto3`` / ``botocore`` — the export object-storage adapter performs every
  SDK call through ``asyncio.to_thread`` (``app/export/storage.py``).

Modules whose import is already guaranteed on the startup thread (for example
``sqlalchemy`` or ``temporalio``) are intentionally not listed; the rule is
about *first* import happening on a worker thread.
"""

from __future__ import annotations

import importlib

# Keep this tuple ordered so tests can assert the exact preload sequence.
# This list is documentation; enforcement lives in
# ``tests/test_thread_import_guard.py`` (a sys.meta_path observer that fails on
# any non-main-thread import), so drift cannot silently pass the suite.
BACKGROUND_THREAD_MODULES: tuple[str, ...] = (
    # MQ watchdog + canary + Tier B publisher / relay (asyncio.to_thread)
    "rocketmq",
    "rocketmq.v5.client",
    "rocketmq.v5.consumer.simple",
    "rocketmq.v5.consumer.push",
    "rocketmq.v5.model",
    "rocketmq.v5.producer",
    # Synchronous Redis client used by the dedup store in the watchdog thread
    "redis",
    # Password verification in asyncio.to_thread; passlib defers argon2 loading
    "passlib.context",
    "passlib.handlers.argon2",
    "argon2",
    # Export object storage calls in asyncio.to_thread
    "boto3",
    "botocore.config",
    "botocore.exceptions",
)


def preload_background_thread_imports() -> None:
    """Import every module in :data:`BACKGROUND_THREAD_MODULES` on this thread.

    Must run at the startup entry before any background thread (or the asyncio
    default executor) is started; see ADR-0007. A missing optional extra is not
    fatal here: the feature that needs it reports the usual actionable error
    when it tries to use it, exactly as it did before preloading existed.
    """
    for name in BACKGROUND_THREAD_MODULES:
        try:
            importlib.import_module(name)
        except ImportError:
            # Optional dependency absent (e.g. ``uv sync`` without the ``mq``
            # extra). In-thread import of the remaining modules stays safe.
            continue
