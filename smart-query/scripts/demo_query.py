#!/usr/bin/env python3
"""M2 demo: login, create a session, ask once and print the SSE stream.

Run against local services (mock generator works offline):

    SMQ_TURN_GENERATOR=mock uv run uvicorn app.query.main:app --port 8002
    uv run --directory backend python ../scripts/demo_query.py --question "最近7天订单量"

Exit code is 0 only when the stream ends with a ``done`` event.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


def _request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 30.0,
) -> urllib.response.addinfourl:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310 - demo uses http(s) URLs
        url, data=data, headers=headers, method=method
    )
    try:
        return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - local demo
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"{method} {url} failed: HTTP {exc.code} {body}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"{method} {url} failed: {exc.reason}") from exc


def _json(response: urllib.response.addinfourl) -> dict[str, Any]:
    with response:
        body = response.read().decode("utf-8")
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise SystemExit(f"expected a JSON object, got {type(parsed).__name__}")
    return parsed


def login(admin_base: str, username: str, password: str, tenant_code: str | None) -> str:
    payload: dict[str, Any] = {"username": username, "password": password}
    if tenant_code:
        payload["tenant_code"] = tenant_code
    body = _json(_request("POST", f"{admin_base}/api/v1/admin/auth/login", payload=payload))
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise SystemExit("login response did not contain access_token")
    return token


def create_session(query_base: str, token: str) -> str:
    body = _json(_request("POST", f"{query_base}/api/v1/query/sessions", token=token))
    session_id = body.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise SystemExit("session response did not contain session_id")
    return session_id


def stream_turn(
    query_base: str,
    token: str,
    session_id: str,
    question: str,
    clarification: str | None,
) -> bool:
    payload: dict[str, Any] = {"question": question}
    if clarification:
        payload["clarification"] = clarification
    request = urllib.request.Request(  # noqa: S310 - demo uses http(s) URLs
        f"{query_base}/api/v1/query/sessions/{session_id}/turns",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    terminal: str | None = None
    try:
        response = urllib.request.urlopen(request, timeout=300)  # noqa: S310 - local demo
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"turn failed: HTTP {exc.code} {body}", file=sys.stderr)
        return False
    with response:
        event_name: str | None = None
        for raw_line in response:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith("event: "):
                event_name = line[len("event: ") :]
                continue
            if not line.startswith("data: "):
                continue
            data = line[len("data: ") :]
            print(f"[{event_name or 'message'}] {data}")
            try:
                parsed = json.loads(data)
            except json.JSONDecodeError:
                parsed = {}
            if event_name == "error":
                terminal = "error"
            elif event_name in {"done", "clarify"}:
                terminal = event_name
            if event_name == "error" and isinstance(parsed, dict):
                error = parsed.get("error")
                code = error.get("code") if isinstance(error, dict) else parsed.get("code")
                print(f"error code: {code}", file=sys.stderr)
            if terminal:
                break
    if terminal != "done":
        print(f"turn did not finish with done (terminal={terminal!r})", file=sys.stderr)
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--admin-base",
        default=os.environ.get("SMQ_ADMIN_API_BASE", "http://localhost:8001"),
    )
    parser.add_argument(
        "--query-base",
        default=os.environ.get("SMQ_QUERY_API_BASE", "http://localhost:8002"),
    )
    parser.add_argument("--username", default=os.environ.get("SMQ_DEMO_USER", "admin@smq.io"))
    parser.add_argument(
        "--password",
        default=os.environ.get("SMQ_DEMO_PASSWORD", "ChangeMe123!"),
    )
    parser.add_argument("--tenant-code", default=os.environ.get("SMQ_DEMO_TENANT"))
    parser.add_argument("--question", default="最近7天订单量")
    parser.add_argument("--clarification", default=None)
    args = parser.parse_args(argv)

    token = login(args.admin_base, args.username, args.password, args.tenant_code)
    session_id = create_session(args.query_base, token)
    print(f"session: {session_id}", file=sys.stderr)
    return (
        0
        if stream_turn(
            args.query_base,
            token,
            session_id,
            args.question,
            args.clarification,
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
