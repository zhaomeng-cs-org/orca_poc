"""YAML/CSV semantic import: dry-run diff, apply, idempotency, whole-file reject."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from httpx import AsyncClient

from tests.conftest import auth_header

FIXTURES = Path(__file__).parent / "fixtures"


def _yaml(datasource_code: str, *, comment: str = "订单事实表") -> dict[str, Any]:
    content = (FIXTURES / "semantic.yaml").read_text(encoding="utf-8")
    content = content.replace("__DATASOURCE_CODE__", datasource_code)
    content = content.replace("comment: 订单事实表", f"comment: {comment}")
    return {"format": "yaml", "content": content}


def _csv(*, tables: str | None = None) -> dict[str, Any]:
    return {
        "format": "csv",
        "tables": tables
        if tables is not None
        else (FIXTURES / "tables.csv").read_bytes().decode("utf-8"),
        "columns": (FIXTURES / "columns.csv").read_bytes().decode("utf-8"),
        "metrics": (FIXTURES / "metrics.csv").read_bytes().decode("utf-8"),
    }


async def _model(
    client: AsyncClient, headers: dict[str, str], datasource_id: object, name: str | None = None
) -> str:
    response = await client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": name or f"import_{uuid.uuid4().hex[:8]}",
            "datasource_id": str(datasource_id),
            "dialect": "pg",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _kinds(items: list[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(item["kind"], item["key"]) for item in items}


async def test_yaml_dry_run_and_apply_is_idempotent(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"], "before_import")
    payload = _yaml(str(semantic_datasource["code"]))

    dry = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": True},
        headers=headers,
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["dry_run"] is True and dry_body["applied"] is False
    assert ("table", "orders") in _kinds(dry_body["created"])
    assert ("column", "orders.region") in _kinds(dry_body["created"])
    assert ("metric", "gmv") in _kinds(dry_body["created"])
    assert dry_body["errors"] == []

    # Dry run wrote nothing.
    tables = await admin_client.get(
        f"/api/v1/admin/semantic-models/{model_id}/tables", headers=headers
    )
    assert tables.json()["total"] == 0

    applied = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": False},
        headers=headers,
    )
    assert applied.status_code == 200, applied.text
    applied_body = applied.json()
    assert applied_body["applied"] is True and applied_body["dry_run"] is False
    assert len(applied_body["created"]) >= 7
    assert applied_body["errors"] == []

    tables = await admin_client.get(
        f"/api/v1/admin/semantic-models/{model_id}/tables", headers=headers
    )
    assert tables.json()["total"] == 1
    columns = await admin_client.get(
        f"/api/v1/admin/tables/{tables.json()['items'][0]['id']}/columns", headers=headers
    )
    assert columns.json()["total"] == 5

    second = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": False},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"] == []
    assert second.json()["updated"] == []
    assert "table:orders" in second.json()["unchanged"]
    assert "metric:gmv" in second.json()["unchanged"]

    changed = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**_yaml(str(semantic_datasource["code"]), comment="订单事实表 v2"), "dry_run": True},
        headers=headers,
    )
    assert changed.status_code == 200
    updated = changed.json()["updated"]
    table_change = next(item for item in updated if item["kind"] == "table")
    assert table_change["before"]["comment"] == "订单事实表"
    assert table_change["after"]["comment"] == "订单事实表 v2"


async def test_csv_import_with_bom(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])

    payload = _csv()
    assert payload["tables"].startswith("\ufeff")  # BOM reaches the parser intact

    dry = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": True},
        headers=headers,
    )
    assert dry.status_code == 200, dry.text
    assert ("table", "orders_csv") in _kinds(dry.json()["created"])
    assert ("column", "orders_csv.region") in _kinds(dry.json()["created"])
    assert ("metric", "gmv_csv") in _kinds(dry.json()["created"])

    applied = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": False},
        headers=headers,
    )
    assert applied.status_code == 200, applied.text
    again = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**payload, "dry_run": False},
        headers=headers,
    )
    assert again.status_code == 200
    assert again.json()["created"] == []
    assert again.json()["updated"] == []

    # The source files really carry a UTF-8 BOM.
    raw = (FIXTURES / "tables.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")


async def test_import_rejects_whole_document(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])

    bad_yaml = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={"format": "yaml", "content": "model: [unclosed", "dry_run": False},
        headers=headers,
    )
    assert bad_yaml.status_code == 422
    assert bad_yaml.json()["error"]["code"] == "SMQ-SEM-003"

    missing_header = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={**_csv(tables="table_name,business_name\norders_csv,x\n"), "dry_run": False},
        headers=headers,
    )
    assert missing_header.status_code == 422
    assert missing_header.json()["error"]["code"] == "SMQ-SEM-003"
    assert missing_header.json()["error"]["details"]["errors"][0]["code"] == "invalid_headers"

    comma_list = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/import",
        json={
            **_csv(
                tables="table_name,business_name,comment,grain,pk_columns,is_visible,"
                'tenant_filter_column\norders_csv,x,,order_id,"order_id,region",true,\n'
            ),
            "dry_run": False,
        },
        headers=headers,
    )
    assert comma_list.status_code == 422
    errors = comma_list.json()["error"]["details"]["errors"]
    assert any(item["code"] == "list_separator" for item in errors)

    tables = await admin_client.get(
        f"/api/v1/admin/semantic-models/{model_id}/tables", headers=headers
    )
    assert tables.json()["total"] == 0
