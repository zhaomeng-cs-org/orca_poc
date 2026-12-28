"""Cross-service contract constants agreed with the architecture owner.

These names are part of the external contract and must not drift between
admin-svc, query-svc and the frontend. SSE transport itself lands in M2; the
event name and error code are frozen here today.
"""

from __future__ import annotations

# Reason attached to ``401 SMQ-AUTH-006`` when a token's permission fingerprint
# no longer matches the current RBAC state. Clients should refresh silently.
PERM_CHANGED_REASON = "perm_changed"

# SSE event emitted when an already-open stream loses authorization (M2).
SSE_EVENT_ERROR = "error"
# SSE event names reserved for M2 (documented now, emitted later).
SSE_EVENT_TOKEN = "token"
SSE_EVENT_MESSAGE = "message"
SSE_EVENT_DONE = "done"

# Header that carries the request/trace correlation id (also echoed in errors).
TRACE_HEADER = "X-Request-ID"
