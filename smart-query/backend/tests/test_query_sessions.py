"""Session persistence, permissions, quota checks and the SSE event contract."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from app.models.query import QuerySession, QueryTurn
from app.models.rbac import Tenant
from app.models.semantic import Release, ReleaseActivation
from app.query.generators import MockTurnGenerator, TurnContext
from app.query.sse import SseProtocolError, SseTurnStream
from app.schemas.query import (
    AcceptedEvent,
    DoneEvent,
    IntentEvent,
    TurnEvent,
)
from app.schemas.quota import (
    EffectiveQuota,
    EffectiveQuotaRead,
    EffectiveQuotaSource,
)
from app.services import query as query_service
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select

from tests.conftest import auth_header, create_user, login
from tests.sse_client import StreamingASGITransport

OWNER_EMAIL = "sse_owner@example.com"
OWNER_PASSWORD = "OwnerPass123!"
OTHER_EMAIL = "sse_other@example.com"
OTHER_PASSWORD = "OtherPass123!"
ALL_EMAIL = "sse_all@example.com"
ALL_PASSWORD = "AllPass123!"
NO_QUERY_EMAIL = "sse_noquery@example.com"
NO_QUERY_PASSWORD = "NoQueryPass123!"
NO_READ_EMAIL = "sse_noread@example.com"
NO_READ_PASSWORD = "NoReadPass123!"


@pytest.fixture
async def streaming_query_client(query_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=StreamingASGITransport(query_app), base_url="http://query.test"
    ) as client:
        yield client


@pytest.fixture
async def active_release(query_app: FastAPI) -> uuid.UUID:
    factory = query_app.state.session_factory
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        current = await session.scalar(
            select(ReleaseActivation).where(
                ReleaseActivation.tenant_id == tenant.id,
                ReleaseActivation.target_type == "tenant",
                ReleaseActivation.is_current.is_(True),
            )
        )
        if current is not None:
            return current.release_id
        latest = await session.scalar(
            select(func.max(Release.version)).where(Release.tenant_id == tenant.id)
        )
        now = datetime.now(UTC)
        release = Release(
            tenant_id=tenant.id,
            version=int(latest or 0) + 1,
            semantic_version=0,
            agent_version=0,
            prompt_version=0,
            snapshot={
                "datasources": [],
                "tables": [],
                "columns": [],
                "metrics": [],
                "synonyms": [],
                "access_policy": {"row_filters": [], "column_masks": []},
            },
            snapshot_hash="0" * 64,
            status="published",
            published_at=now,
        )
        session.add(release)
        await session.flush()
        session.add(
            ReleaseActivation(
                tenant_id=tenant.id,
                release_id=release.release_id,
                target_type="tenant",
                target_key=str(tenant.id),
                is_current=True,
                activated_at=now,
                reason="sse tests",
            )
        )
        await session.commit()
        return release.release_id


async def _token(
    admin_app: FastAPI,
    admin_client: AsyncClient,
    *,
    email: str,
    password: str,
    permissions: list[str] | None = None,
) -> str:
    await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=permissions,
    )
    return await login(admin_client, email, password)


@pytest.fixture
async def owner_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    return await _token(
        admin_app,
        admin_client,
        email=OWNER_EMAIL,
        password=OWNER_PASSWORD,
        permissions=["query:run", "session:read:self"],
    )


@pytest.fixture
async def other_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    return await _token(
        admin_app,
        admin_client,
        email=OTHER_EMAIL,
        password=OTHER_PASSWORD,
        permissions=["query:run", "session:read:self"],
    )


@pytest.fixture
async def all_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    return await _token(
        admin_app,
        admin_client,
        email=ALL_EMAIL,
        password=ALL_PASSWORD,
        permissions=["session:read:all"],
    )


@pytest.fixture
async def no_query_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    return await _token(
        admin_app,
        admin_client,
        email=NO_QUERY_EMAIL,
        password=NO_QUERY_PASSWORD,
        permissions=["session:read:self"],
    )


@pytest.fixture
async def no_read_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    return await _token(
        admin_app,
        admin_client,
        email=NO_READ_EMAIL,
        password=NO_READ_PASSWORD,
        permissions=["query:run"],
    )


async def _create_session(client: AsyncClient, token: str) -> dict[str, Any]:
    response = await client.post("/api/v1/query/sessions", headers=auth_header(token))
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _parse_sse(raw: bytes) -> list[tuple[str, dict[str, Any] | None]]:
    events: list[tuple[str, dict[str, Any] | None]] = []
    for block in raw.decode("utf-8").split("\n\n"):
        if not block.strip():
            continue
        name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data_lines.append(line.removeprefix("data: "))
        assert name is not None
        payload = json.loads("\n".join(data_lines)) if data_lines else None
        events.append((name, payload))
    return events


async def _post_turn(
    client: AsyncClient,
    token: str,
    session_id: str,
    *,
    question: str,
    clarification: str | None = None,
) -> tuple[int, list[tuple[str, dict[str, Any] | None]]]:
    payload: dict[str, Any] = {"question": question}
    if clarification is not None:
        payload["clarification"] = clarification
    response = await client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json=payload,
        headers=auth_header(token),
    )
    events = _parse_sse(response.content) if response.status_code == 200 else []
    return response.status_code, events


def _data_events(
    events: list[tuple[str, dict[str, Any] | None]],
) -> list[tuple[str, dict[str, Any]]]:
    result: list[tuple[str, dict[str, Any]]] = []
    for name, payload in events:
        if name == "ping":
            continue
        assert payload is not None
        result.append((name, payload))
    return result


async def test_create_session_and_read_history(
    query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
) -> None:
    created = await _create_session(query_client, owner_token)
    assert created["release_id"] == str(active_release)
    session_id = created["session_id"]

    detail = await query_client.get(
        f"/api/v1/query/sessions/{session_id}", headers=auth_header(owner_token)
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["turn_count"] == 0
    assert detail.json()["release_id"] == str(active_release)

    turns = await query_client.get(
        f"/api/v1/query/sessions/{session_id}/turns", headers=auth_header(owner_token)
    )
    assert turns.status_code == 200
    assert turns.json() == {
        "items": [],
        "total": 0,
        "limit": 100,
        "offset": 0,
    }


async def test_normal_script_obeys_the_event_sequence(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
) -> None:
    query_app.state.turn_generator = MockTurnGenerator("normal")
    session = await _create_session(streaming_query_client, owner_token)
    status, events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="mock question",
    )
    assert status == 200
    data_events = _data_events(events)
    names = [name for name, _ in data_events]
    assert names == [
        "accepted",
        "intent",
        "semantic_hits",
        "sql_draft",
        "sql_checked",
        "rows_preview",
        "chart_spec",
        "done",
    ]
    assert [payload["seq"] for _, payload in data_events] == list(range(8))
    turn_ids = {payload["turn_id"] for _, payload in data_events}
    assert len(turn_ids) == 1
    assert data_events[0][1]["release_id"] == str(active_release)
    assert data_events[-1][0] == "done"
    assert not any(name in {"error", "clarify"} for name, _ in data_events)
    assert data_events[-1][1]["latency_ms"] == 42

    turns = await streaming_query_client.get(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        headers=auth_header(owner_token),
    )
    assert turns.status_code == 200, turns.text
    assert turns.json()["total"] == 1
    assert turns.json()["items"][0]["status"] == "done"


async def test_clarify_is_terminal_and_clarification_continues(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(query_app.state, "turn_generator", MockTurnGenerator("clarify"))
    session = await _create_session(streaming_query_client, owner_token)

    first_status, first_events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="show revenue",
    )
    assert first_status == 200
    first_data = _data_events(first_events)
    assert [name for name, _ in first_data][-1] == "clarify"
    assert first_data[-1][1]["options"] == ["today", "last_7_days", "last_30_days"]
    assert not any(name == "error" for name, _ in first_data)

    second_status, second_events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="show revenue",
        clarification="last_7_days",
    )
    assert second_status == 200
    second_data = _data_events(second_events)
    assert [name for name, _ in second_data][-1] == "done"
    assert not any(name == "clarify" for name, _ in second_data)

    history = await streaming_query_client.get(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        headers=auth_header(owner_token),
    )
    assert history.status_code == 200
    items = history.json()["items"]
    assert [item["status"] for item in items] == ["clarify", "done"]
    assert items[0]["answer"] == "请选择时间范围"
    assert items[1]["clarification"] == "last_7_days"


def _logged(caplog: pytest.LogCaptureFixture, name: str) -> bool:
    return any(name in record.getMessage() for record in caplog.records)


async def test_error_script_is_a_terminal_without_followup(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    query_app: FastAPI,
) -> None:
    monkeypatch.setattr(query_app.state, "turn_generator", MockTurnGenerator("error"))
    session = await _create_session(streaming_query_client, owner_token)
    status, events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="boom",
    )
    assert status == 200
    data = _data_events(events)
    assert [name for name, _ in data] == ["accepted", "error"]
    error = data[-1][1]
    assert error["code"] == "SMQ-COMMON-500"
    assert error["message"] == "Mock generator failure"
    assert error["details"] == {"reason": "mock_error"}
    assert error["recoverable"] is True
    assert error["suggested_action"] == "retry"

    history = await streaming_query_client.get(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        headers=auth_header(owner_token),
    )
    item = history.json()["items"][0]
    assert item["status"] == "error"
    assert item["error_code"] == "SMQ-COMMON-500"


async def test_heartbeat_ping_does_not_change_seq(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(query_app.state.settings, "sse_heartbeat_seconds", 0.03)
    monkeypatch.setattr(
        query_app.state,
        "turn_generator",
        MockTurnGenerator("normal", event_delay_seconds=0.09),
    )
    session = await _create_session(streaming_query_client, owner_token)
    status, events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="slow mock",
    )
    assert status == 200
    names = [name for name, _ in events]
    first_intent = names.index("intent")
    assert "ping" in names[:first_intent]
    seqs = [payload["seq"] for name, payload in events if name != "ping" and payload]
    assert seqs == list(range(len(seqs)))


async def test_client_disconnect_cancels_generator_and_marks_turn(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowGenerator:
        def __init__(self) -> None:
            self.cancelled = asyncio.Event()
            self.finished = False

        async def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
            try:
                yield AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0))
                yield IntentEvent(intent="query", confidence=0.9)
                await asyncio.sleep(60)
                self.finished = True
            finally:
                self.cancelled.set()

    generator = SlowGenerator()
    monkeypatch.setattr(query_app.state, "turn_generator", generator)
    session = await _create_session(streaming_query_client, owner_token)

    seen: list[str] = []
    async with streaming_query_client.stream(
        "POST",
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        json={"question": "disconnect me"},
        headers=auth_header(owner_token),
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                name = line.removeprefix("event: ")
                if name != "ping":
                    seen.append(name)
                if len(seen) >= 2:
                    break
    assert seen == ["accepted", "intent"]
    await asyncio.wait_for(generator.cancelled.wait(), timeout=5)
    assert generator.finished is False

    factory = query_app.state.session_factory
    turn_status = None
    for _ in range(100):
        async with factory() as db:
            turn = await db.scalar(
                select(QueryTurn)
                .where(QueryTurn.session_id == uuid.UUID(session["session_id"]))
                .order_by(QueryTurn.turn_index.desc())
            )
            if turn is not None:
                turn_status = turn.status
                if turn_status == "cancelled":
                    break
        await asyncio.sleep(0.02)
    assert turn_status == "cancelled"


async def test_terminal_followed_by_event_is_a_protocol_error(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class ViolatingGenerator:
        async def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
            yield AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0))
            yield DoneEvent(latency_ms=1, usage={})
            yield IntentEvent(intent="late", confidence=1.0)

    monkeypatch.setattr(query_app.state, "turn_generator", ViolatingGenerator())
    caplog.set_level(logging.ERROR)
    session = await _create_session(streaming_query_client, owner_token)
    response = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        json={"question": "violate"},
        headers=auth_header(owner_token),
    )
    # The terminal frame was already flushed; the app only has the logs left.
    assert response.status_code == 200
    await response.aread()
    assert _logged(caplog, "sse_generator_yielded_after_terminal")


async def test_transport_raises_on_a_post_terminal_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class FakeRequest:
        async def is_disconnected(self) -> bool:
            await asyncio.sleep(0.01)
            return False

    class FakeState:
        def __init__(self) -> None:
            self.cancelled = False

        async def finish(self, **_: Any) -> None:
            return None

        async def cancel(self, *, event_names: list[str]) -> None:
            self.cancelled = True

    class ViolatingGenerator:
        async def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
            yield AcceptedEvent(release_id=uuid.UUID(int=0))
            yield DoneEvent(latency_ms=1, usage={})
            yield IntentEvent(intent="late", confidence=1.0)

    caplog.set_level(logging.ERROR)
    state = FakeState()
    stream = SseTurnStream(
        request=FakeRequest(),  # type: ignore[arg-type]
        generator=ViolatingGenerator(),
        context=TurnContext(
            session_id=uuid.uuid4(),
            turn_id=uuid.uuid4(),
            release_id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            question="violate",
            clarification=None,
            history=(),
            release_snapshot={},
        ),
        state=state,
        heartbeat_seconds=5,
        turn_timeout_seconds=5,
        terminal_audit_seconds=0.2,
    )
    frames: list[bytes] = []
    with pytest.raises(SseProtocolError):
        async for frame in stream.stream():
            frames.append(frame)
    assert b"event: accepted" in frames[0]
    assert b"event: done" in frames[-1]
    assert state.cancelled is False
    assert _logged(caplog, "sse_generator_yielded_after_terminal")


async def test_timeout_script_returns_dp_008(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(query_app.state.settings, "sse_turn_timeout_seconds", 0.15)
    monkeypatch.setattr(query_app.state.settings, "sse_heartbeat_seconds", 0.03)
    monkeypatch.setattr(
        query_app.state,
        "turn_generator",
        MockTurnGenerator("timeout", timeout_delay_seconds=30),
    )
    session = await _create_session(streaming_query_client, owner_token)
    status, events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="never answers",
    )
    assert status == 200
    data = _data_events(events)
    assert [name for name, _ in data][-1] == "error"
    assert data[-1][1]["code"] == "SMQ-DP-008"
    assert data[-1][1]["recoverable"] is True


async def test_permissions_and_session_visibility(
    query_client: AsyncClient,
    owner_token: str,
    other_token: str,
    all_token: str,
    no_query_token: str,
    no_read_token: str,
    active_release: uuid.UUID,
) -> None:
    denied = await query_client.post("/api/v1/query/sessions", headers=auth_header(no_query_token))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "SMQ-RBAC-001"

    session = await _create_session(query_client, owner_token)
    session_id = session["session_id"]

    other = await query_client.get(
        f"/api/v1/query/sessions/{session_id}", headers=auth_header(other_token)
    )
    assert other.status_code == 404
    assert other.json()["error"]["code"] == "SMQ-COMMON-404"

    other_turn = await query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "steal"},
        headers=auth_header(other_token),
    )
    assert other_turn.status_code == 404

    all_read = await query_client.get(
        f"/api/v1/query/sessions/{session_id}", headers=auth_header(all_token)
    )
    assert all_read.status_code == 200
    all_turns = await query_client.get(
        f"/api/v1/query/sessions/{session_id}/turns", headers=auth_header(all_token)
    )
    assert all_turns.status_code == 200

    no_read = await query_client.get(
        f"/api/v1/query/sessions/{session_id}", headers=auth_header(no_read_token)
    )
    assert no_read.status_code == 403

    missing = await query_client.get(
        f"/api/v1/query/sessions/{uuid.uuid4()}", headers=auth_header(owner_token)
    )
    assert missing.status_code == 404


async def test_quota_exceeded_returns_429_without_creating_a_turn(
    query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_quota(*_: Any, **kwargs: Any) -> EffectiveQuotaRead:
        user_id = kwargs.get("user_id")
        role_keys = kwargs.get("role_keys") or []
        period = kwargs.get("period", "day")
        return EffectiveQuotaRead(
            user_id=user_id,
            role_keys=role_keys,
            period=period,
            effective=EffectiveQuota(
                max_queries=0,
                max_rows=None,
                max_runtime_ms=None,
                max_llm_tokens=None,
            ),
            source=EffectiveQuotaSource(
                max_queries="tenant:test",
                max_rows="none",
                max_runtime_ms="none",
                max_llm_tokens="none",
            ),
        )

    monkeypatch.setattr(query_service, "effective_quota", fake_quota)
    session = await _create_session(query_client, owner_token)
    response = await query_client.post(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        json={"question": "over quota"},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "SMQ-DP-007"

    history = await query_client.get(
        f"/api/v1/query/sessions/{session['session_id']}/turns",
        headers=auth_header(owner_token),
    )
    assert history.json()["total"] == 0


async def test_turn_state_rows_are_persisted(
    streaming_query_client: AsyncClient,
    owner_token: str,
    active_release: uuid.UUID,
    query_app: FastAPI,
) -> None:
    query_app.state.turn_generator = MockTurnGenerator("normal")
    session = await _create_session(streaming_query_client, owner_token)
    status, events = await _post_turn(
        streaming_query_client,
        owner_token,
        session["session_id"],
        question="persist me",
    )
    assert status == 200
    assert _data_events(events)[-1][0] == "done"

    async with query_app.state.session_factory() as db:
        row = await db.scalar(
            select(QueryTurn).where(QueryTurn.session_id == uuid.UUID(session["session_id"]))
        )
        assert row is not None
        assert row.status == "done"
        assert row.trace["events"][-1] == "done"
        assert row.usage == {"prompt_tokens": 0, "completion_tokens": 0}
        assert row.trace["usage"] == row.usage
        session_row = await db.get(QuerySession, uuid.UUID(session["session_id"]))
        assert session_row is not None
        assert session_row.turn_count == 1
