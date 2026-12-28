"""Datasource CRUD, permissions, validation and credential redaction."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.engine import make_url

from tests.conftest import TEST_DB_URL, auth_header, create_user, login

BASE = "/api/v1/admin/datasources"
SECRET_ENV = "SMQ_TEST_CRUD_PG_SECRET"
LEAK_VALUE = "Sup3rLeakSecretValue!"

PG_URL = make_url(TEST_DB_URL)
PG_PASSWORD = PG_URL.password or "smq"


def _payload(secret_ref: str, /, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": f"ds_{uuid.uuid4().hex[:8]}",
        "name": "Analytics PG",
        "dialect": "pg",
        "host": PG_URL.host or "localhost",
        "port": PG_URL.port or 5432,
        "database_name": PG_URL.database or "smq_test",
        "schema_name": None,
        "username": PG_URL.username or "smq",
        "secret_ref": secret_ref,
        "description": "primary analytics",
    }
    payload.update(overrides)
    return payload


def _conn_payload(secret_ref: str, /, **overrides: Any) -> dict[str, Any]:
    """Connection-only body for POST /datasources/test (no code/name)."""
    payload = _payload(secret_ref, **overrides)
    for key in ("code", "name", "description"):
        payload.pop(key, None)
    return payload


@pytest.fixture
def pg_secret_ref(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(
        SECRET_ENV,
        json.dumps({"username": PG_URL.username or "smq", "password": PG_PASSWORD}),
    )
    return f"env:{SECRET_ENV}"


@pytest_asyncio.fixture
async def datasource_admin_token(admin_client: AsyncClient, admin_app: FastAPI) -> str:
    email = "ds-admin@example.com"
    password = "DsAdminPass123!"
    await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["datasource:read", "datasource:write", "datasource:test"],
    )
    return await login(admin_client, email, password)


async def test_requires_token(admin_client: AsyncClient) -> None:
    response = await admin_client.get(BASE)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-002"


async def test_requires_permissions(
    admin_client: AsyncClient, limited_token: str, pg_secret_ref: str
) -> None:
    headers = auth_header(limited_token)
    response = await admin_client.get(BASE, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "datasource:read"

    create = await admin_client.post(BASE, json=_payload(pg_secret_ref), headers=headers)
    assert create.status_code == 403
    assert create.json()["error"]["details"]["required_permission"] == "datasource:write"

    probe = await admin_client.post(
        f"{BASE}/test",
        json=_conn_payload(pg_secret_ref),
        headers=headers,
    )
    assert probe.status_code == 403
    assert probe.json()["error"]["details"]["required_permission"] == "datasource:test"


async def test_crud_lifecycle_and_filters(
    admin_client: AsyncClient, datasource_admin_token: str, pg_secret_ref: str
) -> None:
    headers = auth_header(datasource_admin_token)
    payload = _payload(pg_secret_ref)

    created = await admin_client.post(BASE, json=payload, headers=headers)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["code"] == payload["code"]
    assert body["status"] == "unknown"
    assert body["verification_status"] == "unverified"
    assert body["last_tested_at"] is None
    assert body["secret_ref"] == pg_secret_ref
    assert "password" not in created.text

    # No request path may promote a datasource to verified.
    forged = await admin_client.post(
        BASE, json=_payload(pg_secret_ref, verification_status="verified"), headers=headers
    )
    assert forged.status_code == 422
    datasource_id = body["id"]

    listed = await admin_client.get(
        BASE, params={"dialect": "pg", "status": "unknown", "limit": 10}, headers=headers
    )
    assert listed.status_code == 200, listed.text
    page = listed.json()
    assert page["limit"] == 10 and page["offset"] == 0
    assert page["total"] >= 1
    assert payload["code"] in {item["code"] for item in page["items"]}

    doris_only = await admin_client.get(BASE, params={"dialect": "doris"}, headers=headers)
    assert doris_only.status_code == 200
    assert payload["code"] not in {item["code"] for item in doris_only.json()["items"]}

    fetched = await admin_client.get(f"{BASE}/{datasource_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == datasource_id

    patched = await admin_client.patch(
        f"{BASE}/{datasource_id}",
        json={"name": "Analytics PG (renamed)", "schema_name": "public"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "Analytics PG (renamed)"
    assert patched.json()["schema_name"] == "public"

    deleted = await admin_client.delete(f"{BASE}/{datasource_id}", headers=headers)
    assert deleted.status_code == 204

    missing = await admin_client.get(f"{BASE}/{datasource_id}", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "SMQ-CP-001"


async def test_duplicate_code_conflict(
    admin_client: AsyncClient, datasource_admin_token: str, pg_secret_ref: str
) -> None:
    headers = auth_header(datasource_admin_token)
    payload = _payload(pg_secret_ref)
    first = await admin_client.post(BASE, json=payload, headers=headers)
    assert first.status_code == 201
    second = await admin_client.post(BASE, json=payload, headers=headers)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "SMQ-DS-006"


@pytest.mark.parametrize(
    "overrides",
    [
        {"dialect": "mysql"},
        {"secret_ref": ""},
        {"code": "Bad Code"},
        {"port": 0},
        {"password": "plaintext-should-be-rejected"},
    ],
)
async def test_validation_rejects_bad_payloads(
    admin_client: AsyncClient,
    datasource_admin_token: str,
    pg_secret_ref: str,
    overrides: dict[str, Any],
) -> None:
    headers = auth_header(datasource_admin_token)
    response = await admin_client.post(
        BASE, json=_payload(pg_secret_ref, **overrides), headers=headers
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "SMQ-COMMON-422"
    assert response.json()["error"]["details"]["field_errors"]


async def test_saved_datasource_probe_updates_status(
    admin_client: AsyncClient, datasource_admin_token: str, pg_secret_ref: str
) -> None:
    headers = auth_header(datasource_admin_token)
    created = await admin_client.post(BASE, json=_payload(pg_secret_ref), headers=headers)
    assert created.status_code == 201, created.text
    datasource_id = created.json()["id"]

    probed = await admin_client.post(f"{BASE}/{datasource_id}/test", headers=headers)
    assert probed.status_code == 200, probed.text
    result = probed.json()
    assert result["ok"] is True
    assert result["probe"] == {
        "select_ok": True,
        "write_rejected": True,
        "tx_readonly": True,
    }
    assert result["latency_ms"] >= 0
    assert "PostgreSQL" in result["server_version"]

    refreshed = await admin_client.get(f"{BASE}/{datasource_id}", headers=headers)
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["status"] == "ok"
    assert body["verification_status"] == "unverified"
    assert body["last_tested_at"] is not None
    assert body["readonly_probe_json"]["write_rejected"] is True


async def test_unsaved_probe_and_secret_error(
    admin_client: AsyncClient,
    datasource_admin_token: str,
    pg_secret_ref: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = auth_header(datasource_admin_token)
    ok = await admin_client.post(f"{BASE}/test", json=_conn_payload(pg_secret_ref), headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["probe"]["write_rejected"] is True

    missing_ref = "env:SMQ_TEST_MISSING_SECRET"
    monkeypatch.delenv("SMQ_TEST_MISSING_SECRET", raising=False)
    missing = await admin_client.post(
        f"{BASE}/test", json=_conn_payload(missing_ref), headers=headers
    )
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "SMQ-DS-004"
    assert "SMQ_TEST_MISSING_SECRET" not in missing.text


async def test_probe_failure_hides_credentials_and_logs(
    admin_client: AsyncClient,
    datasource_admin_token: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv(
        "SMQ_TEST_WRONG_PASSWORD",
        json.dumps({"username": PG_URL.username or "smq", "password": LEAK_VALUE}),
    )
    headers = auth_header(datasource_admin_token)
    response = await admin_client.post(
        f"{BASE}/test",
        json=_conn_payload("env:SMQ_TEST_WRONG_PASSWORD"),
        headers=headers,
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "SMQ-DS-002"
    assert LEAK_VALUE not in response.text
    assert LEAK_VALUE not in caplog.text
