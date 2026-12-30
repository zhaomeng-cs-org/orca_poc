"""Server-side query availability for a datasource.

Two inputs, computed on the server and never accepted from a client:

* **verification status** — only a real-instance verification promotes a
  datasource to ``verified``. PostgreSQL is the verified dialect for this
  release; Doris stays ``unverified`` until an operator verifies a real 2.1
  instance (see ``docs/m3-acceptance.md`` item 4), so a Doris datasource must
  not reach the query plane before then.
* **last probe result** — a datasource whose most recent probe failed is taken
  out of the query plane until it is re-tested.

``query_available`` and ``unavailable_reason`` in the datasource read model are
derived from this function; turn creation and the executor provider both refuse
unavailable datasources instead of trusting the UI to hide them.
"""

from __future__ import annotations

from typing import Protocol

UNAVAILABLE_UNVERIFIED = "datasource_unverified"
UNAVAILABLE_PROBE_FAILED = "datasource_probe_failed"


class _DatasourceLike(Protocol):
    dialect: str
    status: str
    verification_status: str


def query_availability(datasource: _DatasourceLike) -> tuple[bool, str | None]:
    """Return ``(query_available, unavailable_reason)`` for one datasource."""
    if datasource.dialect != "pg" and datasource.verification_status != "verified":
        return False, UNAVAILABLE_UNVERIFIED
    if datasource.status == "failed":
        return False, UNAVAILABLE_PROBE_FAILED
    return True, None


__all__ = [
    "UNAVAILABLE_PROBE_FAILED",
    "UNAVAILABLE_UNVERIFIED",
    "query_availability",
]
