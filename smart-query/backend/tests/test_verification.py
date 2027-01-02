"""Verification smoke-check logic (datasource verify, D2).

These assert the check builder and the verified/unverified decision without a
live datasource: the adapter boundary is faked. The API-level wiring (route,
permission, tenant isolation, audit, credential redaction) lives in
``tests/test_datasource_verify_api.py`` and needs the CI PostgreSQL/Redis stack.
"""

from __future__ import annotations

from typing import Any

from app.core.config import Settings
from app.core.errors import DatasourceConnectionError
from app.datasources.base import (
    DatasourceAdapter,
    DatasourceTarget,
    ProbeResult,
    ReadonlyProbe,
    ResolvedSecret,
    SelectResult,
)
from app.schemas.datasources import VerificationStatus
from app.services import datasources as service
from app.services.datasources import _error_mapping_check, _run_verify_checks


class _FakeAdapter(DatasourceAdapter):
    def __init__(
        self,
        *,
        select_ok: bool = True,
        write_rejected: bool = True,
        tx_readonly: bool = True,
        grants_ok: bool = True,
        fail_connect: bool = False,
        returned_rows: int = 0,
    ) -> None:
        super().__init__(
            DatasourceTarget(
                dialect="doris",
                host="h",
                port=9030,
                database_name="db",
                username="u",
                secret_ref="env:X",
            ),
            ResolvedSecret("u", "p"),
            Settings(),
        )
        self.select_ok = select_ok
        self.write_rejected = write_rejected
        self.tx_readonly = tx_readonly
        self.grants_ok = grants_ok
        self.fail_connect = fail_connect
        self.returned_rows = returned_rows

    async def connect(self) -> None:
        if self.fail_connect:
            raise DatasourceConnectionError(details={"reason": "boom"})

    async def ping(self) -> float:
        return 1.0

    async def server_version(self) -> str:
        return "5.7-doris"

    async def probe_readonly(self) -> ProbeResult:
        return ProbeResult(
            ok=self.select_ok and self.write_rejected and self.tx_readonly and self.grants_ok,
            latency_ms=1.0,
            server_version="5.7-doris",
            probe=ReadonlyProbe(
                select_ok=self.select_ok,
                write_rejected=self.write_rejected,
                tx_readonly=self.tx_readonly,
                grants_ok=self.grants_ok,
            ),
        )

    async def run_select(
        self, sql: str, params: tuple[Any, ...] = (), row_limit: int | None = None
    ) -> SelectResult:
        rows = [{"n": index} for index in range(self.returned_rows)]
        limited = rows[: max(1, row_limit or 1)]
        return SelectResult(columns=["n"], rows=limited, truncated=len(rows) > len(limited))

    async def close(self) -> None:
        return None


async def test_all_checks_pass_promotes_to_verified() -> None:
    checks = await _run_verify_checks(_FakeAdapter(returned_rows=6000), "doris", Settings())
    keys = {item.key: item.status for item in checks}
    assert keys["connect"] == "pass"
    assert keys["select_1"] == "pass"
    assert keys["write_rejected"] == "pass"
    assert keys["read_only_auth"] == "pass"
    assert keys["row_limit_truncation"] == "pass"
    assert keys["error_code_mapping"] == "pass"
    status, failed = service._verification_status(checks)
    assert status == "verified" and failed == []


async def test_write_not_rejected_fails_verification() -> None:
    checks = await _run_verify_checks(_FakeAdapter(write_rejected=False), "doris", Settings())
    keys = {item.key: item.status for item in checks}
    assert keys["write_rejected"] == "fail"
    status, failed = service._verification_status(checks)
    assert status == "unverified"
    assert "write_rejected" in failed


async def test_connect_failure_stops_early() -> None:
    checks = await _run_verify_checks(_FakeAdapter(fail_connect=True), "doris", Settings())
    assert [item.status for item in checks] == ["fail"]
    assert checks[0].key == "connect"
    status, failed = service._verification_status(checks)
    assert status == "unverified" and failed == ["connect"]


async def test_truncation_skipped_without_real_data_keeps_unverified() -> None:
    checks = await _run_verify_checks(_FakeAdapter(returned_rows=0), "doris", Settings())
    keys = {item.key: item.status for item in checks}
    assert keys["row_limit_truncation"] == "skipped"
    status, _ = service._verification_status(checks)
    assert status == "unverified"


async def test_doris_error_mapping_check_passes() -> None:
    check = await _error_mapping_check("doris")
    assert check.status == "pass"
    assert "SMQ-DS-002" in check.detail["codes"]
    assert "SMQ-DS-003" in check.detail["codes"]


async def test_pg_error_mapping_check_passes() -> None:
    check = await _error_mapping_check("pg")
    assert check.status == "pass"


def test_verification_status_is_stable_literal() -> None:
    value: VerificationStatus = "verified"
    assert value in {"verified", "unverified"}
