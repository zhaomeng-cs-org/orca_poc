"""M2 Locust scenarios: 1 MiB semantic import and a full mock SSE turn.

Prerequisites:
  * admin-svc and query-svc running against the perf database;
  * env ``SMQ_PERF_MODEL_ID`` = an existing semantic model id;
  * env ``SMQ_PERF_DATASOURCE_CODE`` = its datasource code (default ``perf_pg``);
  * admin login credentials ``SMQ_PERF_USER`` / ``SMQ_PERF_PASSWORD``;
  * query-svc started with ``SMQ_TURN_GENERATOR=mock``.

Run one scenario at a time from this directory (so Locust does not try to read
``backend/pyproject.toml`` as a Locust config), for example:
  uv run locust -f locustfile.py ImportScenario --headless -u 100 -r 10 \
      -t 60s --host http://127.0.0.1:18001 --csv import
  uv run locust -f locustfile.py QueryScenario --headless -u 100 -r 10 \
      -t 30s --host http://127.0.0.1:18002 --csv query

Pre-seed a login token with ``SMQ_PERF_ACCESS_TOKEN`` to keep argon2 login out
of the import measurement; it is optional and the scenarios log in otherwise.
"""

from __future__ import annotations

import os
import time

from locust import HttpUser, constant, task

YAML_TARGET_BYTES = 1_000_000
MODEL_ID = os.environ.get("SMQ_PERF_MODEL_ID", "")
DATASOURCE_CODE = os.environ.get("SMQ_PERF_DATASOURCE_CODE", "perf_pg")
USERNAME = os.environ.get("SMQ_PERF_USER", "admin@smq.io")
PASSWORD = os.environ.get("SMQ_PERF_PASSWORD", "ChangeMe123!")
TENANT_CODE = os.environ.get("SMQ_PERF_TENANT_CODE", "default")
QUESTION = os.environ.get("SMQ_PERF_QUESTION", "最近7天订单量")
ACCESS_TOKEN = os.environ.get("SMQ_PERF_ACCESS_TOKEN", "")


def _build_yaml() -> bytes:
    """Build a valid ~1 MiB YAML document (large comments dominate parsing)."""

    lines = [
        "model:",
        "  name: perf_import",
        "  dialect: pg",
        f"datasource_code: {DATASOURCE_CODE}",
        "tables:",
    ]
    filler = "x" * 4_800
    index = 0
    while len("\n".join(lines).encode("utf-8")) < YAML_TARGET_BYTES:
        index += 1
        lines.extend(
            [
                f"  - table_name: perf_import_{index}",
                f"    business_name: perf table {index}",
                f'    comment: "{filler}{index}"',
                "    columns:",
                "      - column_name: id",
                "        data_type: integer",
                "        business_name: id",
                "      - column_name: amount",
                "        data_type: numeric",
                "        business_name: amount",
            ]
        )
    payload = "\n".join(lines) + "\n"
    # Pad the final comment without adding another table.
    if len(payload.encode("utf-8")) < YAML_TARGET_BYTES:
        payload = payload.replace('"xxxx', '"' + "y" * 4_800, 1)
    return payload.encode("utf-8")


YAML_BYTES = _build_yaml()


class _LoginMixin:
    token: str

    def _login(self) -> None:
        if ACCESS_TOKEN:
            self.token = ACCESS_TOKEN
            return
        response = self.client.post(
            "/api/v1/admin/auth/login",
            json={
                "username": USERNAME,
                "password": PASSWORD,
                "tenant_code": TENANT_CODE,
            },
            name="POST /api/v1/admin/auth/login",
        )
        if response.status_code != 200:
            raise RuntimeError(f"login failed: {response.status_code} {response.text[:200]}")
        self.token = str(response.json()["access_token"])

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class ImportScenario(_LoginMixin, HttpUser):
    """100 concurrent 1 MiB multipart imports with dry_run=true."""

    weight = 1
    wait_time = constant(0)

    def on_start(self) -> None:
        self._login()
        if not MODEL_ID:
            raise RuntimeError("SMQ_PERF_MODEL_ID is required")

    @task
    def import_yaml(self) -> None:
        started = time.perf_counter()
        with self.client.post(
            f"/api/v1/admin/semantic-models/{MODEL_ID}/import",
            headers=self.auth_headers,
            files={"file": ("perf_semantic.yaml", YAML_BYTES, "application/x-yaml")},
            data={"dry_run": "true"},
            catch_response=True,
            name="POST /api/v1/admin/semantic-models/{id}/import",
        ) as response:
            # The concurrency gate turns extra imports into fast 409 (same
            # model) or 429 (global slots). Those are admission decisions, not
            # failures; only 5xx/network errors count as failures.
            if response.status_code in {200, 409, 429}:
                outcome = "import_accepted" if response.status_code == 200 else "import_rejected"
                self.environment.events.request.fire(
                    request_type="IMPORT",
                    name=outcome,
                    response_time=(time.perf_counter() - started) * 1000,
                    response_length=len(response.content),
                    exception=None,
                    context={"status": response.status_code},
                )
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}: {response.text[:200]}")


class QueryScenario(_LoginMixin, HttpUser):
    """Concurrent full SSE turns against the mock generator."""

    weight = 1
    wait_time = constant(0)

    def on_start(self) -> None:
        self._login()
        response = self.client.post(
            "/api/v1/query/sessions",
            headers=self.auth_headers,
            name="POST /api/v1/query/sessions",
        )
        if response.status_code != 201:
            raise RuntimeError(f"session failed: {response.status_code} {response.text[:200]}")
        self.session_id = str(response.json()["session_id"])

    @task
    def ask(self) -> None:
        started = time.perf_counter()
        first_event_at: float | None = None
        terminal: str | None = None
        error: str | None = None
        url = f"/api/v1/query/sessions/{self.session_id}/turns"
        with self.client.post(
            url,
            headers={
                **self.auth_headers,
                "Accept": "text/event-stream",
                "Content-Type": "application/json",
            },
            json={"question": QUESTION},
            stream=True,
            catch_response=True,
            name="POST /api/v1/query/sessions/{id}/turns",
        ) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}: {response.text[:200]}")
                return
            event_name: str | None = None
            for raw_line in response.iter_lines():
                line = (
                    raw_line.decode("utf-8", errors="replace")
                    if isinstance(raw_line, bytes)
                    else raw_line
                )
                if line.startswith("event: "):
                    event_name = line[7:].strip()
                    continue
                if not line.startswith("data: "):
                    continue
                if first_event_at is None:
                    first_event_at = time.perf_counter()
                if event_name in {"done", "error", "clarify"}:
                    terminal = event_name
                    if event_name == "error":
                        error = line[6:][:300]
                    break
        elapsed = time.perf_counter() - started
        self.environment.events.request.fire(
            request_type="SSE",
            name="first_event",
            response_time=(first_event_at - started) * 1000 if first_event_at else elapsed * 1000,
            response_length=0,
            exception=None,
            context={},
        )
        self.environment.events.request.fire(
            request_type="SSE",
            name="turn_total",
            response_time=elapsed * 1000,
            response_length=0,
            exception=None
            if terminal == "done"
            else RuntimeError(error or terminal or "no terminal"),
            context={},
        )
        if terminal != "done":
            response.failure(error or f"terminal={terminal}")
        else:
            response.success()


__all__ = ["YAML_BYTES", "ImportScenario", "QueryScenario"]
