#!/usr/bin/env python3
"""Probe ``/healthz`` for Docker HEALTHCHECK and Kubernetes exec probes.

Usage::

    python /app/healthcheck.py live        # process is serving HTTP (any 200)
    python /app/healthcheck.py readiness   # database and redis are both "ok"

The endpoint itself always returns 200 (see ``build_health_router``), so a
liveness probe must not interpret ``status=degraded`` as dead: that would
restart a healthy process during a Redis/DB blip. Readiness is where the
``checks.database`` / ``checks.redis`` fields matter.

Port selection: ``SMQ_HEALTHCHECK_PORT`` first, then ``SMQ_ADMIN_PORT`` /
``SMQ_QUERY_PORT``, then 8001. Exit codes: 0 healthy, 1 unhealthy.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def _port() -> int:
    for name in ("SMQ_HEALTHCHECK_PORT", "SMQ_ADMIN_PORT", "SMQ_QUERY_PORT"):
        value = os.environ.get(name)
        if value:
            return int(value)
    return 8001


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else os.environ.get("SMQ_HEALTHCHECK_MODE", "live")
    timeout = float(os.environ.get("SMQ_HEALTHCHECK_TIMEOUT", "2"))
    url = f"http://127.0.0.1:{_port()}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - loopback
            payload = json.load(response)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        print(f"healthz probe failed: {exc}", file=sys.stderr)
        return 1

    if mode == "readiness":
        checks = payload.get("checks", {})
        unhealthy = [
            name for name in ("database", "redis") if checks.get(name) != "ok"
        ]
        if unhealthy:
            print(f"not ready: {', '.join(unhealthy)} unavailable", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
