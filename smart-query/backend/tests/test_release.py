"""Release snapshot, gates, activation, rollback and immutability."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from app.models.rbac import Tenant
from app.models.semantic import PromptTemplate
from app.services.release import build_snapshot
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tests.conftest import auth_header, create_datasource, create_user

SECRET_ENV = "SMQ_TEST_SEMANTIC_SECRET"
# A barrier that never fills must fail the round, not hang the suite forever.
BARRIER_TIMEOUT_SECONDS = 10.0
SNAPSHOT_KEYS = {
    "prompts",
    "datasources",
    "tables",
    "columns",
    "metrics",
    "synonyms",
    "access_policy",
}


@pytest.fixture
def probe_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SECRET_ENV, json.dumps({"username": "smq", "password": "smq"}))


async def test_snapshot_embeds_latest_active_prompt_content(admin_app: FastAPI) -> None:
    code = f"sql_prompt_{uuid.uuid4().hex[:8]}"
    async with admin_app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        session.add_all(
            [
                PromptTemplate(
                    tenant_id=tenant.id,
                    code=code,
                    name="old",
                    content="OLD",
                    version=1,
                    status="active",
                ),
                PromptTemplate(
                    tenant_id=tenant.id,
                    code=code,
                    name="new",
                    content="NEW $question",
                    variables=["question"],
                    version=2,
                    status="active",
                ),
                PromptTemplate(
                    tenant_id=tenant.id,
                    code=code,
                    name="newer-archived",
                    content="ARCHIVED",
                    version=3,
                    status="archived",
                ),
            ]
        )
        await session.commit()
        snapshot = await build_snapshot(session, tenant.id, None)
    assert snapshot["prompts"][code]["content"] == "NEW $question"
    assert snapshot["prompts"][code]["version"] == 2
    assert snapshot["prompts"][code]["variables"] == ["question"]


async def _me(client: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get("/api/v1/admin/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _model(
    client: AsyncClient,
    headers: dict[str, str],
    datasource_id: str,
    *,
    dialect: str = "pg",
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": f"model_{uuid.uuid4().hex[:8]}",
            "datasource_id": datasource_id,
            "dialect": dialect,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _table(client: AsyncClient, headers: dict[str, str], model_id: str) -> dict[str, Any]:
    table_name = f"orders_{uuid.uuid4().hex[:6]}"
    response = await client.post(
        f"/api/v1/admin/semantic-models/{model_id}/tables",
        json={"table_name": table_name, "business_name": "订单"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _column(
    client: AsyncClient,
    headers: dict[str, str],
    table_id: str,
    column_name: str,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "column_name": column_name,
        "data_type": "numeric",
        "business_name": column_name,
        "semantic_type": "measure",
    }
    payload.update(overrides)
    response = await client.post(
        f"/api/v1/admin/tables/{table_id}/columns", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _metric(
    client: AsyncClient,
    headers: dict[str, str],
    model_id: str,
    code: str,
    expression_sql: str,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": code,
        "name": code,
        "expression_sql": expression_sql,
    }
    payload.update(overrides)
    response = await client.post(
        f"/api/v1/admin/semantic-models/{model_id}/metrics", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _valid_model(
    client: AsyncClient,
    headers: dict[str, str],
    datasource_id: str,
    *,
    dialect: str = "pg",
) -> tuple[dict[str, Any], dict[str, Any]]:
    me = await _me(client, headers)
    model = await _model(client, headers, datasource_id, dialect=dialect)
    table = await _table(client, headers, model["id"])
    amount = await _column(client, headers, table["id"], "amount")
    metric = await _metric(
        client,
        headers,
        model["id"],
        f"revenue_{uuid.uuid4().hex[:6]}",
        f"{table['table_name']}.amount",
        owner_id=me["id"],
        calibre_note="sum of paid orders",
    )
    return model, {"table": table, "column": amount, "metric": metric}


def _recomputed_hash(snapshot: dict[str, Any]) -> str:
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _create_release(
    client: AsyncClient, headers: dict[str, str], model_ids: list[str] | None
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/admin/releases",
        json={"description": "test release", "model_ids": model_ids or []},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_snapshot_hash_ignores_object_key_order() -> None:
    from app.services.release import snapshot_hash

    first = {"tables": [{"id": "1", "model_id": "m"}], "b": {"y": 2, "x": 3}}
    second = {"b": {"x": 3, "y": 2}, "tables": [{"model_id": "m", "id": "1"}]}
    assert snapshot_hash(first) == snapshot_hash(second)


async def test_publish_passes_all_gates_and_hash_is_stable(
    admin_client: AsyncClient,
    admin_token: str,
    probe_secret: None,
) -> None:
    headers = auth_header(admin_token)
    datasource = await create_datasource(admin_client, admin_token)
    model, refs = await _valid_model(admin_client, headers, str(datasource["id"]))
    release = await _create_release(admin_client, headers, [model["id"]])

    assert set(release["snapshot"]) == SNAPSHOT_KEYS
    assert release["snapshot_hash"] == _recomputed_hash(release["snapshot"])
    assert release["status"] == "draft"
    assert release["semantic_version"] == 1
    snapshot_metrics = release["snapshot"]["metrics"]
    assert [item["id"] for item in snapshot_metrics] == [refs["metric"]["id"]]
    assert release["snapshot"]["access_policy"] == {"row_filters": [], "column_masks": []}

    published = await admin_client.post(
        f"/api/v1/admin/releases/{release['id']}/publish",
        json={},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    body = published.json()
    assert body["release"]["status"] == "published"
    assert body["activation"]["is_current"] is True
    assert body["activation"]["target_type"] == "tenant"
    assert body["warnings"] == []
    assert [gate["gate"] for gate in body["gates"]] == [
        "gate_1",
        "gate_2",
        "gate_3",
        "gate_4",
        "gate_5",
    ]
    assert {gate["status"] for gate in body["gates"]} == {"pass"}

    active = await admin_client.get("/api/v1/admin/releases/active", headers=headers)
    assert active.status_code == 200
    assert active.json()["release_id"] == release["release_id"]

    # Published rows are immutable.
    patched = await admin_client.patch(
        f"/api/v1/admin/releases/{release['id']}",
        json={"description": "changed"},
        headers=headers,
    )
    assert patched.status_code == 409
    assert patched.json()["error"]["code"] == "SMQ-REL-006"
    deleted = await admin_client.delete(f"/api/v1/admin/releases/{release['id']}", headers=headers)
    assert deleted.status_code == 409
    assert deleted.json()["error"]["code"] == "SMQ-REL-006"


async def test_publish_reports_every_gate_at_once(
    admin_client: AsyncClient,
    admin_token: str,
    probe_secret: None,
) -> None:
    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    # Unreachable PG port makes gate_2 fail while the model itself is valid.
    datasource = await admin_client.post(
        "/api/v1/admin/datasources",
        json={
            "code": f"bad_{uuid.uuid4().hex[:8]}",
            "name": "bad probe",
            "dialect": "pg",
            "host": "localhost",
            "port": 5599,
            "database_name": "smq",
            "username": "smq",
            "secret_ref": f"env:{SECRET_ENV}",
        },
        headers=headers,
    )
    assert datasource.status_code == 201, datasource.text
    datasource_id = datasource.json()["id"]
    model = await _model(admin_client, headers, datasource_id)
    table = await _table(admin_client, headers, model["id"])
    await _column(admin_client, headers, table["id"], "amount")
    await _column(
        admin_client,
        headers,
        table["id"],
        "secret_code",
        pii_level="L1",
        mask_rule=None,
    )
    await _metric(
        admin_client,
        headers,
        model["id"],
        "bad_ref",
        "missing_table.missing_column",
        owner_id=me["id"],
        calibre_note="bad expression",
    )
    await _metric(
        admin_client,
        headers,
        model["id"],
        "no_owner",
        f"{table['table_name']}.amount",
    )
    release = await _create_release(admin_client, headers, [model["id"]])

    response = await admin_client.post(
        f"/api/v1/admin/releases/{release['id']}/publish",
        json={"target_type": "user", "target_key": str(uuid.uuid4())},
        headers=headers,
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-REL-003"
    errors = error["details"]["errors"]
    rules = {item["rule"] for item in errors}
    assert {"gate_1", "gate_2", "gate_3", "gate_4", "gate_5"} <= rules
    gates = error["details"]["gates"]
    assert [gate["gate"] for gate in gates] == [
        "gate_1",
        "gate_2",
        "gate_3",
        "gate_4",
        "gate_5",
    ]
    assert all(gate["status"] == "fail" for gate in gates)
    for item in errors:
        assert item["resource_type"]
        assert item["identifier"]
        assert item["message"]
    assert "password" not in json.dumps(error["details"]).lower()
    assert "smq:smq" not in response.text
    # A failed gate must not leak credentials or publish the draft.
    detail = await admin_client.get(f"/api/v1/admin/releases/{release['id']}", headers=headers)
    assert detail.json()["status"] == "draft"


async def test_unverified_doris_datasource_is_a_warning(
    admin_client: AsyncClient, admin_token: str
) -> None:
    headers = auth_header(admin_token)
    datasource = await create_datasource(admin_client, admin_token, dialect="doris")
    model, _refs = await _valid_model(admin_client, headers, str(datasource["id"]), dialect="doris")
    release = await _create_release(admin_client, headers, [model["id"]])
    response = await admin_client.post(
        f"/api/v1/admin/releases/{release['id']}/publish", json={}, headers=headers
    )
    assert response.status_code == 200, response.text
    warnings = response.json()["warnings"]
    assert any(item["rule"] == "gate_2" for item in warnings)
    assert "mock" in warnings[0]["message"]


async def test_concurrent_draft_versions_do_not_collide(
    admin_client: AsyncClient, admin_token: str
) -> None:
    headers = auth_header(admin_token)

    async def create() -> dict[str, Any]:
        response = await admin_client.post(
            "/api/v1/admin/releases", json={"model_ids": []}, headers=headers
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert isinstance(body, dict)
        return body

    first, second = await asyncio.gather(create(), create())
    assert first["version"] != second["version"]
    assert abs(first["version"] - second["version"]) == 1


async def test_activation_switch_rollback_and_single_current(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    probe_secret: None,
) -> None:
    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]
    user_id = await create_user(
        admin_app,
        email=f"release_{uuid.uuid4().hex[:6]}@example.com",
        password="ReleasePass123!",
    )
    user_key = str(user_id)
    datasource = await create_datasource(admin_client, admin_token)
    model, _refs = await _valid_model(admin_client, headers, str(datasource["id"]))

    release1 = await _create_release(admin_client, headers, [model["id"]])
    release2 = await _create_release(admin_client, headers, [model["id"]])
    for release in (release1, release2):
        response = await admin_client.post(
            f"/api/v1/admin/releases/{release['id']}/publish",
            json={"target_type": "user", "target_key": user_key},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    active = await admin_client.get(
        "/api/v1/admin/releases/active",
        params={"target_type": "user", "target_key": user_key},
        headers=headers,
    )
    assert active.json()["release_id"] == release2["release_id"]

    from app.models.semantic import ReleaseActivation

    factory = admin_app.state.session_factory
    async with factory() as session:
        rows = list(
            (
                await session.execute(
                    ReleaseActivation.__table__.select().where(
                        ReleaseActivation.tenant_id == uuid.UUID(tenant_id),
                        ReleaseActivation.target_type == "user",
                        ReleaseActivation.target_key == user_key,
                    )
                )
            ).mappings()
        )
    old = next(row for row in rows if row["release_id"] == uuid.UUID(release1["release_id"]))
    new = next(row for row in rows if row["release_id"] == uuid.UUID(release2["release_id"]))
    assert old["is_current"] is False
    assert old["superseded_by"] == new["id"]
    assert new["is_current"] is True

    before = await admin_client.get("/api/v1/admin/releases", headers=headers)
    rolled = await admin_client.post(
        f"/api/v1/admin/releases/{release2['id']}/rollback",
        json={"targets": [{"target_type": "user", "target_key": user_key}]},
        headers=headers,
    )
    assert rolled.status_code == 200, rolled.text
    body = rolled.json()
    assert body["skipped"] == []
    assert body["activations"][0]["release_id"] == release1["release_id"]
    assert body["activations"][0]["is_current"] is True

    active = await admin_client.get(
        "/api/v1/admin/releases/active",
        params={"target_type": "user", "target_key": user_key},
        headers=headers,
    )
    assert active.json()["release_id"] == release1["release_id"]
    release2_after = await admin_client.get(
        f"/api/v1/admin/releases/{release2['id']}", headers=headers
    )
    assert release2_after.json()["status"] == "published"
    after = await admin_client.get("/api/v1/admin/releases", headers=headers)
    assert after.json()["total"] == before.json()["total"]

    skipped = await admin_client.post(
        f"/api/v1/admin/releases/{release1['id']}/rollback",
        json={"targets": [{"target_type": "user", "target_key": user_key}]},
        headers=headers,
    )
    assert skipped.status_code == 200
    assert skipped.json()["activations"] == []
    assert skipped.json()["skipped"][0]["reason"] == "no_earlier_published_release"

    # The partial unique index is the final guard against two current rows.
    async with factory() as session:
        session.add(
            ReleaseActivation(
                tenant_id=uuid.UUID(tenant_id),
                release_id=uuid.UUID(release2["release_id"]),
                target_type="user",
                target_key=user_key,
                is_current=True,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()


async def _current_activation_count(
    admin_app: FastAPI, tenant_id: str, target_type: str, target_key: str
) -> int:
    from app.models.semantic import ReleaseActivation

    factory = admin_app.state.session_factory
    async with factory() as session:
        rows = list(
            (
                await session.scalars(
                    select(ReleaseActivation).where(
                        ReleaseActivation.tenant_id == uuid.UUID(tenant_id),
                        ReleaseActivation.target_type == target_type,
                        ReleaseActivation.target_key == target_key,
                        ReleaseActivation.is_current.is_(True),
                    )
                )
            ).all()
        )
    return len(rows)


async def _activation_count(
    admin_app: FastAPI, tenant_id: str, target_type: str, target_key: str
) -> int:
    """Count every activation row for a target, current or not.

    A failed publish must leave *no* activation behind, not merely no *current*
    one; asserting only on ``is_current`` would miss a leaked stale row.
    """
    from app.models.semantic import ReleaseActivation

    factory = admin_app.state.session_factory
    async with factory() as session:
        rows = list(
            (
                await session.scalars(
                    select(ReleaseActivation).where(
                        ReleaseActivation.tenant_id == uuid.UUID(tenant_id),
                        ReleaseActivation.target_type == target_type,
                        ReleaseActivation.target_key == target_key,
                    )
                )
            ).all()
        )
    return len(rows)


@pytest.fixture
def commit_error_injector() -> Iterator[dict[str, bool]]:
    """Patch ``AsyncSession.commit`` for one test, restoring it explicitly.

    The patch lives in a fixture rather than the test body so the real method is
    reinstated on teardown even when an assertion fails mid-flight. A
    class-level patch left installed would silently swallow the activation
    commit in later tests, which under xdist shows up as intermittent false
    greens. ``armed`` lets a test finish its setup commits first; only the first
    activation-carrying commit after arming fails.
    """
    from app.models.semantic import ReleaseActivation
    from sqlalchemy.ext.asyncio import AsyncSession

    original_commit = AsyncSession.commit
    state = {"armed": False, "fired": False}

    async def commit_raises_once(self: AsyncSession) -> None:
        carries_activation = any(
            isinstance(obj, ReleaseActivation) for obj in self.identity_map.values()
        )
        if state["armed"] and not state["fired"] and carries_activation:
            state["fired"] = True
            raise IntegrityError(
                "INSERT INTO cp_release_activation", {}, Exception("simulated unique race")
            )
        await original_commit(self)

    AsyncSession.commit = commit_raises_once  # type: ignore[method-assign]
    try:
        yield state
    finally:
        AsyncSession.commit = original_commit  # type: ignore[method-assign]


async def test_concurrent_publish_same_target_never_returns_500(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
) -> None:
    """Concurrent publish of two releases to one target: either 200 or 409."""
    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]

    conflict_rounds = 0
    for _ in range(20):
        releases = [await _create_release(admin_client, headers, []) for _ in range(2)]

        async def publish(release_id: str) -> Any:
            return await admin_client.post(
                f"/api/v1/admin/releases/{release_id}/publish", json={}, headers=headers
            )

        responses = await asyncio.gather(*(publish(release["id"]) for release in releases))
        release_ids = {release["release_id"] for release in releases}
        statuses = [response.status_code for response in responses]
        assert 500 not in statuses, [response.text for response in responses]
        for response in responses:
            assert response.status_code in {200, 409}, response.text
            if response.status_code == 409:
                error = response.json()["error"]
                assert error["code"] == "SMQ-REL-004"
                conflict_on = error["details"]["conflict_on"]
                assert conflict_on["target_type"] == "tenant"
                assert conflict_on["target_key"] == tenant_id
                assert conflict_on["release_id"] in release_ids
                if conflict_on["current_release_id"] is not None:
                    assert uuid.UUID(conflict_on["current_release_id"])
                assert isinstance(error["details"]["suggested_action"], str)
                assert error["details"]["suggested_action"].strip()
                conflict_rounds += 1
        # The invariant still holds: exactly one current activation per target.
        assert await _current_activation_count(admin_app, tenant_id, "tenant", tenant_id) == 1
    # The race is expected to be exercised; the point is that it maps to 409.
    assert conflict_rounds >= 1


async def test_concurrent_first_publish_reports_real_current(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A target with no history still names the winning release in the 409.

    A barrier is placed immediately after the gates run, i.e. right before
    activate() reads and inserts the activation, so both requests enter the
    critical section together rather than merely starting together. Every round
    uses a fresh target and must produce exactly one 409, so the no-history
    sub-case is exercised ten times rather than once.
    """
    from app.services import release as release_service

    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]

    original_run_gates = release_service._run_gates
    gate: list[asyncio.Barrier | None] = [None]

    async def run_gates_then_align(*args: Any, **kwargs: Any) -> Any:
        result = await original_run_gates(*args, **kwargs)
        barrier = gate[0]
        if barrier is not None:
            await asyncio.wait_for(barrier.wait(), timeout=BARRIER_TIMEOUT_SECONDS)
        return result

    monkeypatch.setattr(release_service, "_run_gates", run_gates_then_align)

    for round_index in range(10):
        user_id = await create_user(
            admin_app,
            email=f"race_{uuid.uuid4().hex[:8]}@example.com",
            password="Passw0rd!",
        )
        target_key = str(user_id)
        releases = [await _create_release(admin_client, headers, []) for _ in range(2)]

        async def publish(release_id: str, key: str = target_key) -> Any:
            return await admin_client.post(
                f"/api/v1/admin/releases/{release_id}/publish",
                json={"target_type": "user", "target_key": key},
                headers=headers,
            )

        gate[0] = asyncio.Barrier(2)
        responses = await asyncio.gather(*(publish(release["id"]) for release in releases))
        gate[0] = None
        statuses = [response.status_code for response in responses]
        assert 500 not in statuses, [response.text for response in responses]
        assert statuses.count(200) == 1, [
            round_index,
            [response.text for response in responses],
        ]
        assert statuses.count(409) == 1, [
            round_index,
            [response.text for response in responses],
        ]
        loser_index = statuses.index(409)
        winner = responses[1 - loser_index]
        error = responses[loser_index].json()["error"]
        assert error["code"] == "SMQ-REL-004"
        assert error["details"]["suggested_action"].strip()
        conflict_on = error["details"]["conflict_on"]
        assert conflict_on["target_type"] == "user"
        assert conflict_on["target_key"] == target_key
        assert conflict_on["release_id"] == releases[loser_index]["release_id"]
        # Re-read after the lost race, so never null on a first publish.
        assert conflict_on["current_release_id"] == winner.json()["release"]["release_id"]
        assert await _current_activation_count(admin_app, tenant_id, "user", target_key) == 1


async def test_concurrent_rollback_same_target_never_returns_500(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent rollback of the current release: exactly one 200 and one 409.

    The barrier sits right after the target is resolved and before the current
    activation is read, so both rollbacks race on the same row. Every round
    asserts the loser reports the rollback target as the re-read current and the
    database still holds one current activation.
    """
    from app.services import release as release_service

    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]

    original_resolve_target = release_service._resolve_target
    gate: list[asyncio.Barrier | None] = [None]

    async def resolve_then_align(*args: Any, **kwargs: Any) -> Any:
        resolved = await original_resolve_target(*args, **kwargs)
        barrier = gate[0]
        if barrier is not None:
            await asyncio.wait_for(barrier.wait(), timeout=BARRIER_TIMEOUT_SECONDS)
        return resolved

    monkeypatch.setattr(release_service, "_resolve_target", resolve_then_align)

    for round_index in range(10):
        old_release = await _create_release(admin_client, headers, [])
        current_release = await _create_release(admin_client, headers, [])
        for release in (old_release, current_release):
            published = await admin_client.post(
                f"/api/v1/admin/releases/{release['id']}/publish", json={}, headers=headers
            )
            assert published.status_code == 200, published.text

        async def rollback(release_id: str = current_release["id"]) -> Any:
            return await admin_client.post(
                f"/api/v1/admin/releases/{release_id}/rollback",
                json={"targets": [{"target_type": "tenant", "target_key": tenant_id}]},
                headers=headers,
            )

        gate[0] = asyncio.Barrier(2)
        responses = await asyncio.gather(rollback(), rollback())
        gate[0] = None
        statuses = [response.status_code for response in responses]
        assert 500 not in statuses, [response.text for response in responses]
        assert statuses.count(200) == 1, [
            round_index,
            [response.text for response in responses],
        ]
        assert statuses.count(409) == 1, [
            round_index,
            [response.text for response in responses],
        ]
        error = responses[statuses.index(409)].json()["error"]
        assert error["code"] == "SMQ-REL-004"
        assert error["details"]["suggested_action"].strip()
        conflict_on = error["details"]["conflict_on"]
        assert conflict_on["target_type"] == "tenant"
        assert conflict_on["target_key"] == tenant_id
        assert conflict_on["release_id"] == old_release["release_id"]
        # Re-read at conflict time: the winner already rolled back.
        assert conflict_on["current_release_id"] == old_release["release_id"]
        assert await _current_activation_count(admin_app, tenant_id, "tenant", tenant_id) == 1


async def test_publish_commit_integrity_error_maps_to_409(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    commit_error_injector: dict[str, bool],
) -> None:
    """A commit-time IntegrityError on publish becomes 409, never a 500."""
    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]
    user_id = await create_user(
        admin_app,
        email=f"commit_{uuid.uuid4().hex[:8]}@example.com",
        password="Passw0rd!",
    )
    target_key = str(user_id)
    release = await _create_release(admin_client, headers, [])

    commit_error_injector["armed"] = True
    response = await admin_client.post(
        f"/api/v1/admin/releases/{release['id']}/publish",
        json={"target_type": "user", "target_key": target_key},
        headers=headers,
    )

    assert commit_error_injector["fired"], (
        "the injected commit failure never reached the activation commit"
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-REL-004"
    assert error["details"]["suggested_action"].strip()
    conflict_on = error["details"]["conflict_on"]
    assert conflict_on["target_type"] == "user"
    assert conflict_on["target_key"] == target_key
    assert conflict_on["release_id"] == release["release_id"]
    # The insert was rolled back, so the re-read finds no current activation.
    assert conflict_on["current_release_id"] is None
    # Nothing from the failed publish leaked: still draft, no activation at all.
    stored = await admin_client.get(f"/api/v1/admin/releases/{release['id']}", headers=headers)
    assert stored.status_code == 200, stored.text
    assert stored.json()["status"] == "draft"
    assert await _activation_count(admin_app, tenant_id, "user", target_key) == 0


async def test_rollback_commit_integrity_error_maps_to_409(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    commit_error_injector: dict[str, bool],
) -> None:
    """A commit-time IntegrityError on rollback becomes 409 and changes nothing."""
    headers = auth_header(admin_token)
    me = await _me(admin_client, headers)
    tenant_id = me["tenant"]["id"]
    old_release = await _create_release(admin_client, headers, [])
    current_release = await _create_release(admin_client, headers, [])
    for release in (old_release, current_release):
        published = await admin_client.post(
            f"/api/v1/admin/releases/{release['id']}/publish", json={}, headers=headers
        )
        assert published.status_code == 200, published.text

    # Arm only after the setup publishes so their activation commits pass.
    commit_error_injector["armed"] = True
    response = await admin_client.post(
        f"/api/v1/admin/releases/{current_release['id']}/rollback",
        json={"targets": [{"target_type": "tenant", "target_key": tenant_id}]},
        headers=headers,
    )

    assert commit_error_injector["fired"], (
        "the injected commit failure never reached the activation commit"
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-REL-004"
    assert error["details"]["suggested_action"].strip()
    conflict_on = error["details"]["conflict_on"]
    assert conflict_on["target_type"] == "tenant"
    assert conflict_on["target_key"] == tenant_id
    assert conflict_on["release_id"] == old_release["release_id"]
    # The rollback was rolled back: the target still points at the newer release.
    assert conflict_on["current_release_id"] == current_release["release_id"]
    assert await _current_activation_count(admin_app, tenant_id, "tenant", tenant_id) == 1
