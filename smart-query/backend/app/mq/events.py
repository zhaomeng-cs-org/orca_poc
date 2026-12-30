"""Event-type catalogue and the Tier A outbox allow-list.

Two delivery guarantees share this catalogue:

* **Tier A** (``cp.release.activated`` / ``cp.agent.activated`` /
  ``cp.semantic.changed``) travels through ``cp_outbox`` in the business
  transaction and is relayed later.
* **Tier B** (``query.completed`` / ``query.failed`` / ``query.slow``) is sent
  directly, best-effort, and may be dropped after three attempts.

The outbox allow-list is deliberately a closed constant (not a setting): a
mutation may only announce these three event types. Audit records are **not**
events — they are written synchronously in the same transaction as the state
change and must never reach the bus, so ``AUDIT_ACTIONS`` is asserted disjoint
from :data:`OUTBOX_ALLOWED_EVENT_TYPES`.
"""

from __future__ import annotations

from typing import Final

RELEASE_ACTIVATED: Final = "cp.release.activated"
AGENT_ACTIVATED: Final = "cp.agent.activated"
SEMANTIC_CHANGED: Final = "cp.semantic.changed"

QUERY_COMPLETED: Final = "query.completed"
QUERY_FAILED: Final = "query.failed"
QUERY_SLOW: Final = "query.slow"

TIER_A_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {RELEASE_ACTIVATED, AGENT_ACTIVATED, SEMANTIC_CHANGED}
)

# The only event types ``app.outbox.service.enqueue`` accepts. Anything else
# (in particular an audit action) is a programming error, not a runtime input.
OUTBOX_ALLOWED_EVENT_TYPES: Final[frozenset[str]] = TIER_A_EVENT_TYPES

TIER_B_EVENT_TYPES: Final[frozenset[str]] = frozenset({QUERY_COMPLETED, QUERY_FAILED, QUERY_SLOW})

# Audit actions are recorded to ``dp_audit_query_log`` in the business
# transaction. They are listed here only so tests can prove the bus never
# carries them.
AUDIT_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "release.activated",
        "release.published",
        "release.rolled_back",
        "query.denied",
    }
)


class UnknownEventTypeError(ValueError):
    """Raised when a caller tries to enqueue a non-allow-listed outbox event."""


def assert_outbox_event_type(event_type: str) -> None:
    """Lock the outbox to Tier A; audit and ad-hoc types are rejected."""
    if event_type not in OUTBOX_ALLOWED_EVENT_TYPES:
        raise UnknownEventTypeError(
            f"event_type {event_type!r} is not allowed in the Tier A outbox"
        )
