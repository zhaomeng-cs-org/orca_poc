"""Agent/prompt version allocation, publication and immutability."""

from __future__ import annotations

import asyncio
import uuid

from app.models.semantic import AgentConfig
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from tests.conftest import auth_header


async def _agent(
    client: AsyncClient, headers: dict[str, str], name: str, **overrides: object
) -> dict[str, object]:
    payload: dict[str, object] = {"name": name, "llm_model": "openai/gpt-4o-mini"}
    payload.update(overrides)
    response = await client.post("/api/v1/admin/agents", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _prompt(client: AsyncClient, headers: dict[str, str], code: str) -> dict[str, object]:
    response = await client.post(
        "/api/v1/admin/prompt-templates",
        json={
            "code": code,
            "name": code,
            "content": "Answer with {{question}}",
            "variables": [{"name": "question"}],
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def test_agent_and_prompt_version_publish_is_immutable(
    admin_client: AsyncClient,
    admin_token: str,
    limited_token: str,
) -> None:
    headers = auth_header(admin_token)
    name = f"agent_{uuid.uuid4().hex[:8]}"
    first = await _agent(admin_client, headers, name, temperature=0.1)
    second = await _agent(admin_client, headers, name, temperature=0.2)
    assert first["version"] == 1
    assert second["version"] == 2
    assert first["status"] == "draft"

    published = await admin_client.post(
        f"/api/v1/admin/agents/{first['id']}/publish", headers=headers
    )
    assert published.status_code == 200, published.text
    assert published.json()["status"] == "active"
    immutable = await admin_client.patch(
        f"/api/v1/admin/agents/{first['id']}",
        json={"temperature": 0.9},
        headers=headers,
    )
    assert immutable.status_code == 409
    assert immutable.json()["error"]["code"] == "SMQ-AGT-003"
    assert (
        await admin_client.delete(f"/api/v1/admin/agents/{first['id']}", headers=headers)
    ).status_code == 409

    promoted = await admin_client.post(
        f"/api/v1/admin/agents/{second['id']}/publish", headers=headers
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "active"
    archived = await admin_client.get(f"/api/v1/admin/agents/{first['id']}", headers=headers)
    assert archived.json()["status"] == "archived"

    code = f"prompt_{uuid.uuid4().hex[:8]}"
    prompt1 = await _prompt(admin_client, headers, code)
    prompt2 = await _prompt(admin_client, headers, code)
    assert (prompt1["version"], prompt2["version"]) == (1, 2)
    p1 = await admin_client.post(
        f"/api/v1/admin/prompt-templates/{prompt1['id']}/publish", headers=headers
    )
    assert p1.status_code == 200
    p2 = await admin_client.post(
        f"/api/v1/admin/prompt-templates/{prompt2['id']}/publish", headers=headers
    )
    assert p2.status_code == 200
    assert p2.json()["status"] == "active"
    assert (
        await admin_client.patch(
            f"/api/v1/admin/prompt-templates/{prompt2['id']}",
            json={"content": "changed"},
            headers=headers,
        )
    ).status_code == 409
    assert (
        await admin_client.delete(
            f"/api/v1/admin/prompt-templates/{prompt2['id']}", headers=headers
        )
    ).status_code == 409

    release = await admin_client.post(
        "/api/v1/admin/releases", json={"model_ids": []}, headers=headers
    )
    assert release.status_code == 201, release.text
    assert release.json()["agent_version"] == 2
    assert release.json()["prompt_version"] == 2

    listing = await admin_client.get("/api/v1/admin/agents", params={"name": name}, headers=headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 2

    assert (
        await admin_client.get("/api/v1/admin/agents", headers=auth_header(limited_token))
    ).status_code == 403


async def test_concurrent_publish_leaves_single_active_version(
    admin_client: AsyncClient, admin_app: FastAPI, admin_token: str
) -> None:
    """Two drafts of one agent published concurrently must leave one active."""
    headers = auth_header(admin_token)
    name = f"concurrent_{uuid.uuid4().hex[:8]}"
    ids: list[str] = []
    for _ in range(2):
        body = await _agent(admin_client, headers, name)
        ids.append(str(body["id"]))

    async def publish(agent_id: str) -> int:
        response = await admin_client.post(
            f"/api/v1/admin/agents/{agent_id}/publish", headers=headers
        )
        return response.status_code

    statuses = await asyncio.gather(publish(ids[0]), publish(ids[1]))
    # The advisory lock serialises the archive-then-activate pair, so both
    # publishes should succeed while only one row stays active.
    assert list(statuses) == [200, 200], statuses

    me = await admin_client.get("/api/v1/admin/auth/me", headers=headers)
    tenant_id = uuid.UUID(me.json()["tenant"]["id"])
    factory = admin_app.state.session_factory
    async with factory() as session:
        active = list(
            (
                await session.scalars(
                    select(AgentConfig).where(
                        AgentConfig.tenant_id == tenant_id,
                        AgentConfig.name == name,
                        AgentConfig.status == "active",
                    )
                )
            ).all()
        )
    assert len(active) == 1, f"{len(active)} active versions of {name}"
