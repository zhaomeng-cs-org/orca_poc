"""CSV export: safety layer, permission rechecks, idempotent pages and storage."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.core.config import Settings
from app.core.errors import DependencyUnavailableError, ErrorCode
from app.core.redis import PrincipalSnapshot
from app.datasources.base import SelectResult
from app.export import activities, service
from app.export.activities import ExportDependencies, ExportPrincipal, guarded_identity
from app.export.gateway import TemporalGateway
from app.export.storage import S3Storage
from app.models.query import ExportTask, QuerySession, QuerySql, QueryTurn
from app.models.rbac import Tenant
from app.models.semantic import Release
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from temporalio.exceptions import ApplicationError

from tests.conftest import auth_header, create_user, login

EXPORT_EMAIL = "export_owner@example.com"
EXPORT_PASSWORD = "ExportPass123!"
OTHER_EMAIL = "export_other@example.com"
OTHER_PASSWORD = "OtherExportPass123!"
NO_EXPORT_EMAIL = "export_none@example.com"
NO_EXPORT_PASSWORD = "NoExportPass123!"

SQL = "SELECT id, amount FROM orders ORDER BY id"
SNAPSHOT: dict[str, Any] = {
    "datasources": [
        {
            "id": "ds1",
            "code": "warehouse",
            "name": "warehouse",
            "dialect": "pg",
            "verification_status": "verified",
        }
    ],
    "tables": [
        {"id": "t1", "table_name": "orders", "is_visible": True},
    ],
    "columns": [
        {"id": "c1", "table_id": "t1", "column_name": "id"},
        {"id": "c2", "table_id": "t1", "column_name": "amount"},
    ],
    "metrics": [],
    "synonyms": [],
    "access_policy": {"row_filters": [], "column_masks": []},
}


class FakeDatasetExecutor:
    """Serves the count wrapper and pages from one deterministic row list."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, int | None, int]] = []

    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        offset_match = re.search(r"OFFSET (\d+)", sql)
        offset = int(offset_match.group(1)) if offset_match else 0
        self.calls.append((sql, row_limit, offset))
        if "__smq_count" in sql:
            return SelectResult(
                columns=["__smq_count"],
                rows=[{"__smq_count": len(self.rows)}],
                truncated=False,
            )
        limit = int(row_limit or 200)
        return SelectResult(
            columns=["id", "amount"],
            rows=self.rows[offset : offset + limit],
            truncated=False,
        )


class FakeProvider:
    def __init__(self, executor: FakeDatasetExecutor) -> None:
        self.executor = executor
        self.opens = 0

    async def open(self, snapshot: dict[str, Any]) -> Any:
        self.opens += 1
        return self.executor

    async def close(self, executor: Any) -> None:
        return None


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.presigns: list[tuple[str, int | None]] = []

    async def put(self, key: str, data: bytes, *, content_type: str = "text/csv") -> None:
        self.objects[key] = data

    async def get(self, key: str) -> bytes:
        return self.objects[key]

    async def put_file(self, key: str, fileobj: Any) -> None:
        self.objects[key] = fileobj.read()

    async def head(self, key: str) -> Any:
        if key not in self.objects:
            return None
        from app.export.storage import ObjectInfo

        return ObjectInfo(key=key, size=len(self.objects[key]))

    async def presign(self, key: str, *, expires_in: int | None = None) -> str:
        self.presigns.append((key, expires_in))
        return f"https://storage.test/{key}?sig={len(self.presigns)}&expires=900"

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


def _rows(count: int) -> list[dict[str, Any]]:
    return [{"id": index, "amount": Decimal(f"{index}.50")} for index in range(1, count + 1)]


async def _tenant_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        return tenant.id


async def _create_release(app: FastAPI, snapshot: dict[str, Any]) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        from sqlalchemy import func

        latest = await session.scalar(
            select(func.max(Release.version)).where(Release.tenant_id == tenant.id)
        )
        release = Release(
            tenant_id=tenant.id,
            version=int(latest or 0) + 1,
            snapshot=snapshot,
            snapshot_hash="0" * 64,
            status="published",
            published_at=datetime.now(UTC),
        )
        session.add(release)
        await session.commit()
        await session.refresh(release)
        return release.release_id


async def _create_task(
    app: FastAPI,
    *,
    user_id: uuid.UUID,
    release_id: uuid.UUID | None,
    sql_text: str = SQL,
    page_size: int = 2,
    turn_id: uuid.UUID | None = None,
) -> uuid.UUID:
    _, _, digest = guarded_identity(
        sql_text,
        "pg",
        SNAPSHOT,
        ExportPrincipal(tenant_id=await _tenant_id(app)),
    )
    async with app.state.session_factory() as session:
        task = ExportTask(
            tenant_id=await _tenant_id(app),
            user_id=user_id,
            turn_id=turn_id,
            release_id=release_id,
            status="pending",
            format="csv",
            page_size=page_size,
            guarded_sql=sql_text,
            source_sql=sql_text,
            sql_ir_hash=digest,
            dialect="pg",
        )
        session.add(task)
        await session.commit()
        await session.refresh(task)
        return task.id


async def _export_user(app: FastAPI) -> uuid.UUID:
    return await create_user(
        app,
        email=EXPORT_EMAIL,
        password=EXPORT_PASSWORD,
        permission_codes=["query:export", "query:run", "session:read:self"],
    )


@pytest.fixture
async def export_owner(admin_app: FastAPI) -> uuid.UUID:
    return await _export_user(admin_app)


@pytest.fixture
async def owner_token(admin_client: AsyncClient, export_owner: uuid.UUID) -> str:
    return await login(admin_client, EXPORT_EMAIL, EXPORT_PASSWORD)


@pytest.fixture
async def dataset() -> FakeDatasetExecutor:
    return FakeDatasetExecutor(_rows(5))


@pytest.fixture
async def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
async def deps(
    query_app: FastAPI, dataset: FakeDatasetExecutor, storage: FakeStorage
) -> ExportDependencies:
    return ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=storage,
        executor_provider=FakeProvider(dataset),
    )


async def _run_all_pages(
    deps: ExportDependencies, task_id: uuid.UUID, *, page_size: int
) -> dict[str, Any]:
    payload = {"task_id": str(task_id)}
    plan = await activities.plan_pages(payload)
    for page_no in range(1, int(plan["pages_total"]) + 1):
        page = await activities.fetch_page({**payload, "page_no": page_no, "page_size": page_size})
        await activities.write_csv_chunk(
            {
                **payload,
                "page_no": page_no,
                "columns": page["columns"],
                "rows": page["rows"],
            }
        )
    return await activities.finalize(payload)


# ---------------------------------------------------------------------------
# activities: paging, CSV, idempotency
# ---------------------------------------------------------------------------


async def test_export_pages_are_idempotent_and_produce_one_bom_csv(
    query_app: FastAPI,
    deps: ExportDependencies,
    storage: FakeStorage,
    export_owner: uuid.UUID,
) -> None:
    activities.configure(deps)
    release_id = await _create_release(query_app, SNAPSHOT)
    task_id = await _create_task(
        query_app, user_id=export_owner, release_id=release_id, page_size=2
    )
    payload = {"task_id": str(task_id)}

    plan = await activities.plan_pages(payload)
    assert plan["pages_total"] == 3
    page1 = await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})
    first = await activities.write_csv_chunk(
        {
            **payload,
            "page_no": 1,
            "columns": page1["columns"],
            "rows": page1["rows"],
        }
    )
    # A Temporal retry of the same page overwrites the same object and must not
    # double count bytes or move pages_done.
    again = await activities.write_csv_chunk(
        {
            **payload,
            "page_no": 1,
            "columns": page1["columns"],
            "rows": page1["rows"],
        }
    )
    assert first["key"] == again["key"]
    async with query_app.state.session_factory() as session:
        after_retry = await session.get(ExportTask, task_id)
        assert after_retry is not None
        assert after_retry.pages_done == 1
        assert after_retry.bytes == first["bytes"]

    for page_no in (2, 3):
        page = await activities.fetch_page({**payload, "page_no": page_no, "page_size": 2})
        await activities.write_csv_chunk(
            {
                **payload,
                "page_no": page_no,
                "columns": page["columns"],
                "rows": page["rows"],
            }
        )

    result = await activities.finalize(payload)
    assert result["reused"] is False
    data = storage.objects[result["object_key"]]
    assert data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    lines = text.splitlines()
    assert lines[0] == "id,amount"
    assert len(lines) == 6  # header + 5 rows
    assert lines[1] == "1,1.50"
    assert not any(".parts/" in key for key in storage.objects)

    async with query_app.state.session_factory() as session:
        task = await session.get(ExportTask, task_id)
        assert task is not None
        assert task.status == "succeeded"
        assert task.pages_done == 3
        assert task.bytes == len(data)
        assert task.object_key == result["object_key"]

    # A whole-job rerun reuses the final object instead of recomposing it.
    rerun = await activities.finalize(payload)
    assert rerun["reused"] is True
    assert rerun["bytes"] == len(data)


async def test_export_page_row_limit_and_offset_come_from_the_safety_layer(
    query_app: FastAPI,
    deps: ExportDependencies,
    dataset: FakeDatasetExecutor,
    export_owner: uuid.UUID,
) -> None:
    activities.configure(deps)
    release_id = await _create_release(query_app, SNAPSHOT)
    task_id = await _create_task(
        query_app, user_id=export_owner, release_id=release_id, page_size=2
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)
    await activities.fetch_page({**payload, "page_no": 2, "page_size": 2})

    page_calls = [(sql, limit, offset) for sql, limit, offset in dataset.calls if "OFFSET 2" in sql]
    assert page_calls, dataset.calls
    sql, limit, offset = page_calls[-1]
    assert "LIMIT 2 OFFSET 2" in sql.replace("\n", " ")
    assert limit == 2
    assert offset == 2


# ---------------------------------------------------------------------------
# two-moment permission rechecks
# ---------------------------------------------------------------------------


async def test_export_without_permission_at_start_writes_nothing(
    query_app: FastAPI,
    deps: ExportDependencies,
    storage: FakeStorage,
    admin_app: FastAPI,
) -> None:
    activities.configure(deps)
    revoke_user = await create_user(
        admin_app,
        email=NO_EXPORT_EMAIL,
        password=NO_EXPORT_PASSWORD,
        permission_codes=["query:run"],
    )
    release_id = await _create_release(query_app, SNAPSHOT)
    task_id = await _create_task(query_app, user_id=revoke_user, release_id=release_id)

    with pytest.raises(ApplicationError) as caught:
        await activities.plan_pages({"task_id": str(task_id)})

    assert caught.value.non_retryable is True
    assert caught.value.type == str(ErrorCode.PERMISSIONS_CHANGED)
    assert storage.objects == {}


async def test_export_revoked_before_page_three_keeps_earlier_parts(
    query_app: FastAPI,
    deps: ExportDependencies,
    storage: FakeStorage,
    export_owner: uuid.UUID,
) -> None:
    activities.configure(deps)
    release_id = await _create_release(query_app, SNAPSHOT)
    task_id = await _create_task(query_app, user_id=export_owner, release_id=release_id)
    payload = {"task_id": str(task_id)}
    plan = await activities.plan_pages(payload)
    assert plan["pages_total"] == 3
    for page_no in (1, 2):
        page = await activities.fetch_page({**payload, "page_no": page_no, "page_size": 2})
        await activities.write_csv_chunk(
            {**payload, "page_no": page_no, "columns": page["columns"], "rows": page["rows"]}
        )

    # Revoke query:export from the user's role between page 2 and page 3.
    async with query_app.state.session_factory() as session:
        from app.models.rbac import Permission, RolePermission, UserRole

        role_ids = (
            await session.scalars(select(UserRole.role_id).where(UserRole.user_id == export_owner))
        ).all()
        permission_id = await session.scalar(
            select(Permission.id).where(Permission.code == "query:export")
        )
        assert permission_id is not None
        for role_id in role_ids:
            row = await session.scalar(
                select(RolePermission).where(
                    RolePermission.role_id == role_id,
                    RolePermission.permission_id == permission_id,
                )
            )
            if row is not None:
                await session.delete(row)
        await session.commit()

    with pytest.raises(ApplicationError) as caught:
        await activities.fetch_page({**payload, "page_no": 3, "page_size": 2})

    assert caught.value.non_retryable is True
    assert caught.value.type == str(ErrorCode.PERMISSIONS_CHANGED)
    assert "password" not in str(caught.value.message).lower()
    part_keys = sorted(key for key in storage.objects if ".parts/" in key)
    assert len(part_keys) == 2
    assert all("page-00001" in key or "page-00002" in key for key in part_keys)
    assert not any("page-00003" in key for key in storage.objects)

    await activities.mark_failed(
        {
            "task_id": str(task_id),
            "error_code": str(ErrorCode.PERMISSIONS_CHANGED),
            "error_message": caught.value.message,
        }
    )
    async with query_app.state.session_factory() as session:
        task = await session.get(ExportTask, task_id)
        assert task is not None
        assert task.status == "failed"
        assert task.error_code == str(ErrorCode.PERMISSIONS_CHANGED)
        assert "password" not in (task.error_message or "").lower()


async def test_export_permission_is_checked_on_every_page(
    query_app: FastAPI,
    deps: ExportDependencies,
    export_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activities.configure(deps)
    release_id = await _create_release(query_app, SNAPSHOT)
    task_id = await _create_task(query_app, user_id=export_owner, release_id=release_id)

    calls = {"count": 0}
    original = activities.load_principal_snapshot

    async def flipping(session: Any, user_id: uuid.UUID) -> PrincipalSnapshot | None:
        calls["count"] += 1
        snapshot = await original(session, user_id)
        if snapshot is None:
            return None
        # call 1 = start, calls 2-3 = pages 1-2, call 4 = page 3
        if calls["count"] >= 4:
            return PrincipalSnapshot(
                user_id=snapshot.user_id,
                tenant_id=snapshot.tenant_id,
                email=snapshot.email,
                username=snapshot.username,
                display_name=snapshot.display_name,
                is_superuser=snapshot.is_superuser,
                status=snapshot.status,
                perm_fp=snapshot.perm_fp,
                permissions=[code for code in snapshot.permissions if code != "query:export"],
                roles=snapshot.roles,
            )
        return snapshot

    monkeypatch.setattr(activities, "load_principal_snapshot", flipping)
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)
    for page_no in (1, 2):
        await activities.fetch_page({**payload, "page_no": page_no, "page_size": 2})
    assert calls["count"] == 3
    with pytest.raises(ApplicationError) as caught:
        await activities.fetch_page({**payload, "page_no": 3, "page_size": 2})
    assert caught.value.type == str(ErrorCode.PERMISSIONS_CHANGED)
    assert calls["count"] == 4


# ---------------------------------------------------------------------------
# sync cap, service wiring and API
# ---------------------------------------------------------------------------


async def test_export_sync_cap_is_a_module_constant_not_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert service.SYNC_EXECUTION_HARD_TIMEOUT_SECONDS == 20
    assert "sync_execution_hard_timeout_seconds" not in Settings.model_fields
    assert not any("sync" in name and "timeout" in name for name in Settings.model_fields)

    async def slow_plan(payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {"pages_total": 0}

    monkeypatch.setattr(activities, "plan_pages", slow_plan)
    monkeypatch.setattr(service, "SYNC_EXECUTION_HARD_TIMEOUT_SECONDS", 0.01)
    deps = ExportDependencies(
        settings=Settings(),
        session_factory=None,  # type: ignore[arg-type]
        storage=FakeStorage(),
    )
    outcome = await service.run_export_inline(deps, task_id=uuid.uuid4(), page_size=10)
    assert outcome.completed is False
    assert outcome.error is None  # timeout means "hand off", not "fail"


async def test_export_storage_presign_ttl_and_resign() -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def generate_presigned_url(self, operation: str, **kwargs: Any) -> str:
            self.calls.append({"operation": operation, **kwargs})
            return f"https://minio.test/object?X-Amz-Expires={kwargs['ExpiresIn']}"

    client = FakeClient()
    storage = S3Storage(
        bucket="smq-exports",
        endpoint_url=None,
        region="us-east-1",
        access_key="key",
        secret_key="secret",
        presign_ttl_seconds=900,
        client=client,
    )
    first = await storage.presign("tenant/2026-12/x.csv")
    second = await storage.presign("tenant/2026-12/x.csv")
    assert "X-Amz-Expires=900" in first
    assert first == second  # same TTL, the API re-signs on every poll
    assert [call["Params"]["Key"] for call in client.calls] == [
        "tenant/2026-12/x.csv",
        "tenant/2026-12/x.csv",
    ]
    assert all(call["ExpiresIn"] == 900 for call in client.calls)


async def test_export_storage_creates_bucket_lazily_on_first_write() -> None:
    from botocore.exceptions import ClientError  # type: ignore[import-untyped]

    class BucketClient:
        def __init__(self) -> None:
            self.head_calls = 0
            self.create_calls = 0
            self.puts: list[str] = []

        def head_bucket(self, **kwargs: Any) -> None:
            self.head_calls += 1
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadBucket")

        def create_bucket(self, **kwargs: Any) -> None:
            self.create_calls += 1

        def put_object(self, **kwargs: Any) -> None:
            self.puts.append(str(kwargs["Key"]))

    client = BucketClient()
    storage = S3Storage(
        bucket="smq-exports",
        endpoint_url=None,
        region="us-east-1",
        access_key="key",
        secret_key="secret",
        client=client,
    )
    await storage.put("a.csv", b"a\n")
    await storage.put("b.csv", b"b\n")
    assert client.create_calls == 1
    # The bucket probe is cached: the second write does not re-check.
    assert client.head_calls == 1
    assert client.puts == ["a.csv", "b.csv"]


async def _create_session_and_turn(
    app: FastAPI, *, user_id: uuid.UUID, release_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_id = await _tenant_id(app)
    async with app.state.session_factory() as session:
        query_session = QuerySession(
            tenant_id=tenant_id,
            user_id=user_id,
            release_id=release_id,
            status="active",
            turn_count=1,
        )
        session.add(query_session)
        await session.flush()
        turn = QueryTurn(
            tenant_id=tenant_id,
            session_id=query_session.id,
            turn_index=1,
            question="orders",
            status="done",
        )
        session.add(turn)
        await session.flush()
        session.add(
            QuerySql(
                tenant_id=tenant_id,
                turn_id=turn.id,
                release_id=release_id,
                draft_sql=SQL,
                rewritten_sql=SQL,
                sql_hash="0" * 64,
                dialect="pg",
                status="ok",
                row_count=5,
                duration_ms=12,
            )
        )
        await session.commit()
        return query_session.id, turn.id


@pytest.fixture
async def api_setup(
    query_app: FastAPI,
    export_owner: uuid.UUID,
    deps: ExportDependencies,
    storage: FakeStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    release_id = await _create_release(query_app, SNAPSHOT)
    session_id, turn_id = await _create_session_and_turn(
        query_app, user_id=export_owner, release_id=release_id
    )
    monkeypatch.setattr(query_app.state, "export_deps", deps, raising=False)
    monkeypatch.setattr(
        query_app.state,
        "temporal_gateway",
        TemporalGateway(query_app.state.settings),
        raising=False,
    )
    return {
        "release_id": release_id,
        "session_id": session_id,
        "turn_id": turn_id,
        "storage": storage,
        "deps": deps,
    }


async def test_export_api_sync_completes_and_progress_resigns(
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
) -> None:
    response = await query_client.post(
        "/api/v1/query/exports",
        json={
            "turn_id": str(api_setup["turn_id"]),
            "page_size": 2,
        },
        headers=auth_header(owner_token),
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["pages_total"] == 3
    assert body["pages_done"] == 3
    assert body["download_url"]

    progress = await query_client.get(
        f"/api/v1/query/exports/{body['task_id']}",
        headers=auth_header(owner_token),
    )
    assert progress.status_code == 200, progress.text
    second = progress.json()
    assert second["status"] == "succeeded"
    assert second["download_url"] != body["download_url"]  # re-signed per poll
    assert second["bytes"] == body["bytes"]


async def test_export_api_hides_other_users_tasks(
    admin_app: FastAPI,
    admin_client: AsyncClient,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
) -> None:
    created = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"]), "page_size": 2},
        headers=auth_header(owner_token),
    )
    assert created.status_code == 202, created.text
    task_id = created.json()["task_id"]

    await create_user(
        admin_app,
        email=OTHER_EMAIL,
        password=OTHER_PASSWORD,
        permission_codes=["query:export"],
    )
    other_token = await _login_other(admin_client)
    response = await query_client.get(
        f"/api/v1/query/exports/{task_id}", headers=auth_header(other_token)
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == str(ErrorCode.NOT_FOUND)


async def _login_other(admin_client: AsyncClient) -> str:
    from tests.conftest import login_tokens

    tokens = await login_tokens(admin_client, OTHER_EMAIL, OTHER_PASSWORD)
    token = tokens["access_token"]
    assert isinstance(token, str)
    return token


async def test_export_api_temporal_unavailable_is_a_503(
    query_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_inline(*args: Any, **kwargs: Any) -> service.InlineOutcome:
        return service.InlineOutcome(completed=False)

    class DownGateway:
        async def start_export(self, *, task_id: uuid.UUID, payload: dict[str, Any]) -> str:
            raise DependencyUnavailableError(
                "Export orchestration is temporarily unavailable",
                details={"reason": "temporal_unavailable", "retryable": True},
            )

    monkeypatch.setattr("app.export.api.run_export_inline", slow_inline)
    monkeypatch.setattr(query_app.state, "temporal_gateway", DownGateway(), raising=False)
    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"]), "page_size": 2},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == str(ErrorCode.DB_POOL_TIMEOUT)  # SMQ-SYS-001 class
    assert error["details"]["reason"] == "temporal_unavailable"

    task_id = uuid.UUID(response.headers.get("X-Task-Id", str(uuid.uuid4())))
    async with query_app.state.session_factory() as session:
        rows = (await session.scalars(select(ExportTask))).all()
    failed = [row for row in rows if row.status == "failed"]
    assert failed, "timed-out task must be marked failed, not left pending"
    assert failed[-1].error_code == str(ErrorCode.DB_POOL_TIMEOUT)
    assert task_id is not None


async def test_export_api_timeout_hands_off_to_the_workflow(
    query_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def timed_out(*args: Any, **kwargs: Any) -> service.InlineOutcome:
        return service.InlineOutcome(completed=False)

    class RecordingGateway:
        def __init__(self) -> None:
            self.payloads: list[dict[str, Any]] = []

        async def start_export(self, *, task_id: uuid.UUID, payload: dict[str, Any]) -> str:
            self.payloads.append(payload)
            return f"smq-export-{task_id}"

    gateway = RecordingGateway()
    monkeypatch.setattr("app.export.api.run_export_inline", timed_out)
    monkeypatch.setattr(query_app.state, "temporal_gateway", gateway, raising=False)

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"]), "page_size": 2},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["workflow_id"] == f"smq-export-{body['task_id']}"
    assert body["status"] in {"pending", "running"}
    assert body["download_url"] is None
    assert gateway.payloads[0]["sql_ir_hash"]
    assert gateway.payloads[0]["page_size"] == 2

    async with query_app.state.session_factory() as session:
        task = await session.get(ExportTask, uuid.UUID(body["task_id"]))
        assert task is not None
        assert task.temporal_workflow_id == body["workflow_id"]


async def test_export_api_requires_query_export_permission(
    admin_app: FastAPI,
    admin_client: AsyncClient,
    query_client: AsyncClient,
    api_setup: dict[str, Any],
) -> None:
    await create_user(
        admin_app,
        email=NO_EXPORT_EMAIL,
        password=NO_EXPORT_PASSWORD,
        permission_codes=["query:run"],
    )
    token = await login(admin_client, NO_EXPORT_EMAIL, NO_EXPORT_PASSWORD)
    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"])},
        headers=auth_header(token),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == str(ErrorCode.PERMISSION_DENIED)


async def test_export_api_rejects_client_supplied_sql(
    query_client: AsyncClient, owner_token: str, api_setup: dict[str, Any]
) -> None:
    """No compatibility path: echoing sql_text/sql_ir_hash is a 422."""
    response = await query_client.post(
        "/api/v1/query/exports",
        json={
            "turn_id": str(api_setup["turn_id"]),
            "sql_text": "SELECT id FROM customers",
            "sql_ir_hash": "a" * 64,
        },
        headers=auth_header(owner_token),
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == str(ErrorCode.VALIDATION_FAILED)
    fields = {item["field"] for item in error["details"]["field_errors"]}
    assert {"sql_text", "sql_ir_hash"} <= {field.split(".")[-1] for field in fields}


async def test_export_api_hides_another_users_turn(
    admin_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
) -> None:
    other_id = await create_user(
        admin_app,
        email=OTHER_EMAIL,
        password=OTHER_PASSWORD,
        permission_codes=["query:export"],
    )
    _, other_turn = await _create_session_and_turn(
        admin_app, user_id=other_id, release_id=api_setup["release_id"]
    )
    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(other_turn)},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["details"]["reason"] == "turn_not_found"


async def test_export_api_rejects_a_blocked_turn(
    query_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
) -> None:
    async with query_app.state.session_factory() as session:
        row = await session.scalar(select(QuerySql).where(QuerySql.turn_id == api_setup["turn_id"]))
        assert row is not None
        row.status = "blocked"
        row.error_code = str(ErrorCode.SQL_FORBIDDEN)
        row.details = {"rule": "column_not_allowed"}
        await session.commit()

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"])},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"]["reason"] == "turn_not_exportable"


async def test_export_api_uses_the_turn_record_not_the_request(
    query_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
    dataset: FakeDatasetExecutor,
) -> None:
    turn_sql = "SELECT id, amount FROM orders WHERE amount > 0 ORDER BY id"
    async with query_app.state.session_factory() as session:
        row = await session.scalar(select(QuerySql).where(QuerySql.turn_id == api_setup["turn_id"]))
        assert row is not None
        row.draft_sql = turn_sql
        row.rewritten_sql = turn_sql
        await session.commit()

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"]), "page_size": 2},
        headers=auth_header(owner_token),
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "succeeded"
    async with query_app.state.session_factory() as session:
        task_row = await session.get(ExportTask, uuid.UUID(response.json()["task_id"]))
        assert task_row is not None
        # The stored guarded SQL is exactly the turn record, not any request
        # input; source_sql is the draft the safety layer is re-run over.
        assert task_row.guarded_sql == turn_sql
        assert task_row.source_sql == turn_sql
    executed = [sql for sql, _, _ in dataset.calls]
    assert executed, "export must execute SQL"
    assert all("amount > 0" in sql for sql in executed)
    assert all("customers" not in sql for sql in executed)


async def test_export_api_revoked_permission_fails_before_any_execution(
    query_app: FastAPI,
    query_client: AsyncClient,
    owner_token: str,
    api_setup: dict[str, Any],
    dataset: FakeDatasetExecutor,
    export_owner: uuid.UUID,
) -> None:
    """The safety layer re-runs with current permissions; revoked means no SQL."""
    async with query_app.state.session_factory() as session:
        from app.models.rbac import Permission, RolePermission, UserRole

        role_ids = (
            await session.scalars(select(UserRole.role_id).where(UserRole.user_id == export_owner))
        ).all()
        permission_id = await session.scalar(
            select(Permission.id).where(Permission.code == "query:export")
        )
        assert permission_id is not None
        for role_id in role_ids:
            link = await session.scalar(
                select(RolePermission).where(
                    RolePermission.role_id == role_id,
                    RolePermission.permission_id == permission_id,
                )
            )
            if link is not None:
                await session.delete(link)
        await session.commit()

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(api_setup["turn_id"]), "page_size": 2},
        headers=auth_header(owner_token),
    )
    assert response.status_code in {401, 403}, response.text
    assert dataset.calls == []


def test_to_app_error_preserves_the_activity_reason() -> None:
    """A failed page's own reason must not be flattened to export_failed."""
    unavailable = ApplicationError(
        "Datasource is not available for queries",
        {"code": str(ErrorCode.VALIDATION_FAILED), "reason": "datasource_unverified"},
        non_retryable=True,
        type=str(ErrorCode.VALIDATION_FAILED),
    )
    mapped = service.to_app_error(unavailable)
    assert mapped.details["reason"] == "datasource_unverified"
    assert mapped.code == ErrorCode.VALIDATION_FAILED

    # Anything without a reason keeps the historical fallback.
    fallback = service.to_app_error(RuntimeError("boom"))
    assert fallback.details["reason"] == "export_failed"
