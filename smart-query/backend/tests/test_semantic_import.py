"""YAML/CSV semantic import: dry-run diff, apply, idempotency, whole-file reject."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from httpx import AsyncClient, Response

from tests.conftest import auth_header

FIXTURES = Path(__file__).parent / "fixtures"
MAX_IMPORT_BYTES = 5 * 1024 * 1024


def _yaml(datasource_code: str, *, comment: str = "订单事实表") -> dict[str, Any]:
    content = (FIXTURES / "semantic.yaml").read_text(encoding="utf-8")
    content = content.replace("__DATASOURCE_CODE__", datasource_code)
    content = content.replace("comment: 订单事实表", f"comment: {comment}")
    return {"format": "yaml", "content": content}


def _yaml_bytes(datasource_code: str) -> bytes:
    content = (FIXTURES / "semantic.yaml").read_text(encoding="utf-8")
    return content.replace("__DATASOURCE_CODE__", datasource_code).encode("utf-8")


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


def _import_url(model_id: str) -> str:
    return f"/api/v1/admin/semantic-models/{model_id}/import"


async def _post_file(
    client: AsyncClient,
    headers: dict[str, str],
    model_id: str,
    filename: str,
    content: bytes,
    *,
    dry_run: bool = True,
    field: str = "file",
) -> Response:
    return await client.post(
        _import_url(model_id),
        files={field: (filename, content, "application/octet-stream")},
        data={"dry_run": "true" if dry_run else "false"},
        headers=headers,
    )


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


async def test_multipart_yaml_matches_json(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])
    payload = {**_yaml(str(semantic_datasource["code"])), "dry_run": True}

    as_json = await admin_client.post(_import_url(model_id), json=payload, headers=headers)
    assert as_json.status_code == 200, as_json.text

    as_file = await _post_file(
        admin_client,
        headers,
        model_id,
        "semantic.yaml",
        _yaml_bytes(str(semantic_datasource["code"])),
    )
    assert as_file.status_code == 200, as_file.text
    assert as_file.json() == as_json.json()

    # A UTF-8 BOM is tolerated and does not change the parsed document.
    with_bom = await _post_file(
        admin_client,
        headers,
        model_id,
        "semantic.yml",
        b"\xef\xbb\xbf" + _yaml_bytes(str(semantic_datasource["code"])),
    )
    assert with_bom.status_code == 200, with_bom.text
    assert with_bom.json() == as_json.json()


async def test_multipart_csv_matches_json(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])
    payload = {**_csv(), "dry_run": True}

    as_json = await admin_client.post(_import_url(model_id), json=payload, headers=headers)
    assert as_json.status_code == 200, as_json.text
    assert ("table", "orders_csv") in _kinds(as_json.json()["created"])

    as_parts = await admin_client.post(
        _import_url(model_id),
        files={
            "tables": ("tables.csv", payload["tables"].encode("utf-8"), "text/csv"),
            "columns": ("columns.csv", payload["columns"].encode("utf-8"), "text/csv"),
            "metrics": ("metrics.csv", payload["metrics"].encode("utf-8"), "text/csv"),
        },
        data={"dry_run": "true"},
        headers=headers,
    )
    assert as_parts.status_code == 200, as_parts.text
    assert as_parts.json() == as_json.json()

    # A single CSV file is classified by its header; missing parts are empty.
    only_tables = await _post_file(
        admin_client,
        headers,
        model_id,
        "tables.csv",
        (FIXTURES / "tables.csv").read_bytes(),
    )
    assert only_tables.status_code == 200, only_tables.text
    assert _kinds(only_tables.json()["created"]) == {("table", "orders_csv")}
    assert only_tables.json()["errors"] == []


async def test_multipart_rejects_unknown_extension_and_content_type(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])

    wrong_extension = await _post_file(
        admin_client, headers, model_id, "semantic.txt", b"model: {}"
    )
    assert wrong_extension.status_code == 422
    body = wrong_extension.json()
    assert body["error"]["code"] == "SMQ-SEM-003"
    assert body["error"]["details"]["errors"][0]["code"] == "unsupported_file_type"

    wrong_csv_part = await admin_client.post(
        _import_url(model_id),
        files={"columns": ("columns.txt", b"x", "text/plain")},
        data={"dry_run": "true"},
        headers=headers,
    )
    assert wrong_csv_part.status_code == 422
    assert wrong_csv_part.json()["error"]["details"]["errors"][0]["code"] == (
        "unsupported_file_type"
    )

    unsupported = await admin_client.post(
        _import_url(model_id),
        content=b"format=yaml",
        headers={**headers, "Content-Type": "text/plain"},
    )
    assert unsupported.status_code == 415
    assert unsupported.json()["error"]["code"] == "SMQ-COMMON-415"


async def test_multipart_rejects_oversized_file(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])

    too_big = await _post_file(
        admin_client,
        headers,
        model_id,
        "semantic.yaml",
        b"x" * (MAX_IMPORT_BYTES + 1),
    )
    assert too_big.status_code == 413
    body = too_big.json()
    assert body["error"]["code"] == "SMQ-COMMON-413"
    assert body["error"]["details"]["max_bytes"] == MAX_IMPORT_BYTES


async def test_json_import_rejects_oversized_body_before_reading(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    """The JSON path shares the 5 MiB cap and rejects from Content-Length."""
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])

    too_big = await admin_client.post(
        _import_url(model_id),
        json={"format": "yaml", "content": "x" * (MAX_IMPORT_BYTES + 1)},
        headers=headers,
    )
    assert too_big.status_code == 413, too_big.text
    body = too_big.json()
    assert body["error"]["code"] == "SMQ-COMMON-413"
    assert body["error"]["details"]["max_bytes"] == MAX_IMPORT_BYTES


async def test_multipart_part_content_type_must_match_suffix(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"])
    yaml_bytes = _yaml_bytes(str(semantic_datasource["code"]))

    yaml_as_csv = await admin_client.post(
        _import_url(model_id),
        files={"file": ("semantic.yaml", yaml_bytes, "text/csv")},
        headers=headers,
    )
    assert yaml_as_csv.status_code == 415, yaml_as_csv.text
    assert yaml_as_csv.json()["error"]["code"] == "SMQ-COMMON-415"
    assert yaml_as_csv.json()["error"]["details"]["errors"][0]["code"] == "content_type_mismatch"

    csv_as_yaml = await admin_client.post(
        _import_url(model_id),
        files={
            "tables": (
                "tables.csv",
                (FIXTURES / "tables.csv").read_bytes(),
                "application/yaml",
            )
        },
        headers=headers,
    )
    assert csv_as_yaml.status_code == 415, csv_as_yaml.text
    assert csv_as_yaml.json()["error"]["details"]["errors"][0]["code"] == "content_type_mismatch"

    # A matching concrete type still parses.
    matching = await admin_client.post(
        _import_url(model_id),
        files={"file": ("semantic.yaml", yaml_bytes, "application/yaml")},
        data={"dry_run": "true"},
        headers=headers,
    )
    assert matching.status_code == 200, matching.text
