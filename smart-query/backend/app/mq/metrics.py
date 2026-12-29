"""Process-wide MQ counters exposed via ``/healthz.mq_metrics``.

This is the Prometheus stand-in until a metrics endpoint is added: tier B
drops (``mq_send_dropped_total{event_type}``), relay outcomes
(``mq_outbox_*``) and watchdog events all land in one registry.
"""

from __future__ import annotations

from app.mq.watchdog import MetricsCounters

MQ_METRICS = MetricsCounters()
