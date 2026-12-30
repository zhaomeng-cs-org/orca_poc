"""Cross-service contract constants agreed with the architecture owner.

These names are part of the external contract and must not drift between
admin-svc, query-svc and the frontend. ``docs/openapi/sse.json`` is the
generated-from-here view of the SSE contract; ``tests/test_sse_contract_artifact.py``
asserts the two agree.
"""

from __future__ import annotations

# Reason attached to ``401 SMQ-AUTH-006`` when a token's permission fingerprint
# no longer matches the current RBAC state. Clients should refresh silently.
PERM_CHANGED_REASON = "perm_changed"

# SSE event names. ``SSE_EVENT_ORDER`` is the canonical ordered list of the
# per-turn contract (``docs/openapi/sse.json`` mirrors it for the frontend and
# a pytest asserts the two never drift).
SSE_EVENT_ACCEPTED = "accepted"
SSE_EVENT_INTENT = "intent"
SSE_EVENT_SEMANTIC_HITS = "semantic_hits"
SSE_EVENT_SQL_DRAFT = "sql_draft"
SSE_EVENT_SQL_CHECKED = "sql_checked"
SSE_EVENT_ROWS_PREVIEW = "rows_preview"
SSE_EVENT_CHART_SPEC = "chart_spec"
SSE_EVENT_DONE = "done"
SSE_EVENT_ERROR = "error"
SSE_EVENT_CLARIFY = "clarify"

SSE_EVENT_ORDER: tuple[str, ...] = (
    SSE_EVENT_ACCEPTED,
    SSE_EVENT_INTENT,
    SSE_EVENT_SEMANTIC_HITS,
    SSE_EVENT_SQL_DRAFT,
    SSE_EVENT_SQL_CHECKED,
    SSE_EVENT_ROWS_PREVIEW,
    SSE_EVENT_CHART_SPEC,
    SSE_EVENT_DONE,
    SSE_EVENT_ERROR,
    SSE_EVENT_CLARIFY,
)

# Exactly one of these ends every turn; no frame may follow it.
SSE_TERMINAL_EVENTS: frozenset[str] = frozenset(
    {SSE_EVENT_DONE, SSE_EVENT_ERROR, SSE_EVENT_CLARIFY}
)

# Heartbeat: ``event: ping`` with no ``data`` line, not part of the seq.
SSE_PING_EVENT = "ping"

# Every data frame carries these transport fields; ``seq`` starts at 0 and is
# monotonic within a turn (a ping does not consume a seq).
SSE_ENVELOPE_FIELDS: tuple[str, ...] = ("seq", "turn_id")
SSE_SEQ_START = 0

# Reserved token-lifecycle events kept for the M2 stream-auth refresh path.
SSE_EVENT_TOKEN = "token"
SSE_EVENT_MESSAGE = "message"

# Header that carries the request/trace correlation id (also echoed in errors).
TRACE_HEADER = "X-Request-ID"
