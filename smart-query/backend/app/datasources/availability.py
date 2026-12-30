"""Server-side query availability for a datasource.

Three inputs, computed on the server and never accepted from a client:

* **verification status** — only a real-instance verification promotes a
  datasource to ``verified``. PostgreSQL is the verified dialect for this
  release; Doris stays ``unverified`` until an operator verifies a real 2.1
  instance (see ``docs/m3-acceptance.md`` item 4), so a Doris datasource must
  not reach the query plane before then. M3 has **no API** that writes
  ``verified``: it is a reviewed manual SQL change with real smoke evidence
  (``docs/pre-launch-checklist.md`` section 二 step 11).
* **last probe result** — a datasource whose most recent probe failed is taken
  out of the query plane until it is re-tested.
* **config fingerprint** — the connection coordinates last admitted by the
  server are hashed on create and on every successful probe. If the row's
  current coordinates no longer hash to that value, the config changed after it
  was admitted/probed, so it is unavailable until re-probed. This is what stops
  ``PATCH {"dialect": "pg"}`` (or a host/secret_ref edit) from smuggling a
  never-probed target into the query plane.

``query_available`` and ``unavailable_reason`` in the datasource read model are
derived from this function; turn creation, export preparation and the executor
provider all refuse unavailable datasources instead of trusting the UI to hide
them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Protocol

UNAVAILABLE_UNVERIFIED = "datasource_unverified"
UNAVAILABLE_PROBE_FAILED = "datasource_probe_failed"

#: Fields that define the network target. Editing any of them invalidates the
#: fingerprint; editing ``name``/``description``/``code`` does not.
CONNECTION_FIELDS: tuple[str, ...] = (
    "dialect",
    "host",
    "port",
    "database_name",
    "schema_name",
    "username",
    "secret_ref",
)


class _DatasourceLike(Protocol):
    dialect: str
    status: str
    verification_status: str
    config_fingerprint: str | None


def config_fingerprint(datasource: Any) -> str:
    """Hash the connection coordinates a probe would actually dial."""
    values = [getattr(datasource, field, None) for field in CONNECTION_FIELDS]
    payload = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def query_availability(datasource: _DatasourceLike) -> tuple[bool, str | None]:
    """Return ``(query_available, unavailable_reason)`` for one datasource."""
    stored = getattr(datasource, "config_fingerprint", None)
    if stored is not None and stored != config_fingerprint(datasource):
        # Coordinates changed since the server admitted/probed them: the row no
        # longer describes a target that was ever checked.
        return False, UNAVAILABLE_UNVERIFIED
    if datasource.dialect != "pg" and datasource.verification_status != "verified":
        return False, UNAVAILABLE_UNVERIFIED
    if datasource.status == "failed":
        return False, UNAVAILABLE_PROBE_FAILED
    return True, None


__all__ = [
    "CONNECTION_FIELDS",
    "UNAVAILABLE_PROBE_FAILED",
    "UNAVAILABLE_UNVERIFIED",
    "config_fingerprint",
    "query_availability",
]
