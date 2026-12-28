"""Resolve ``secret_ref`` values into credentials without ever logging them.

Supported references (M1):

* ``env:VARIABLE`` — the variable holds a JSON object
  ``{"username": "...", "password": "..."}`` (a single ``"user:password"``
  string is also accepted);
* ``k8s-file:/path`` — a mounted Kubernetes secret: either a JSON file or a
  directory containing ``username`` and ``password`` files.

Every failure raises :class:`SecretUnresolvedError` with a reason category
only; the reference content and any credential value stay out of the message,
details and logs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

from app.core.errors import SecretUnresolvedError
from app.datasources.base import ResolvedSecret

ENV_PREFIX = "env:"
FILE_PREFIX = "k8s-file:"


def _parse_payload(raw: str, *, source: str) -> ResolvedSecret:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        if source == "env" and ":" in raw:
            username, _, password = raw.partition(":")
            if username and password:
                return ResolvedSecret(username=username, password=password)
        raise SecretUnresolvedError(
            "Datasource secret is not valid JSON",
            details={"reason": "invalid_payload", "source": source},
        ) from None

    if not isinstance(payload, dict):
        raise SecretUnresolvedError(
            "Datasource secret must be a JSON object",
            details={"reason": "invalid_payload", "source": source},
        )
    mapping = cast("dict[str, Any]", payload)
    secret_password = mapping.get("password")
    secret_username = mapping.get("username", "")
    if not isinstance(secret_password, str) or not secret_password:
        raise SecretUnresolvedError(
            "Datasource secret has no password entry",
            details={"reason": "missing_password", "source": source},
        )
    if secret_username is not None and not isinstance(secret_username, str):
        raise SecretUnresolvedError(
            "Datasource secret username must be a string",
            details={"reason": "invalid_username", "source": source},
        )
    return ResolvedSecret(username=secret_username or "", password=secret_password)


class SecretResolver:
    """Turn a ``secret_ref`` into a :class:`ResolvedSecret` (no caching)."""

    def resolve(self, secret_ref: str) -> ResolvedSecret:
        if secret_ref.startswith(ENV_PREFIX):
            return self._from_env(secret_ref.removeprefix(ENV_PREFIX))
        if secret_ref.startswith(FILE_PREFIX):
            return self._from_file(secret_ref.removeprefix(FILE_PREFIX))
        raise SecretUnresolvedError(
            "Unsupported datasource secret reference scheme",
            details={"reason": "unsupported_scheme"},
        )

    def _from_env(self, variable: str) -> ResolvedSecret:
        if not variable:
            raise SecretUnresolvedError(
                "Datasource secret reference has no env variable",
                details={"reason": "missing_reference", "source": "env"},
            )
        raw = os.environ.get(variable)
        if raw is None:
            raise SecretUnresolvedError(
                "Datasource secret env variable is not set",
                details={"reason": "missing_reference", "source": "env"},
            )
        return _parse_payload(raw, source="env")

    def _from_file(self, raw_path: str) -> ResolvedSecret:
        if not raw_path:
            raise SecretUnresolvedError(
                "Datasource secret reference has no path",
                details={"reason": "missing_reference", "source": "k8s-file"},
            )
        path = Path(raw_path)
        try:
            if path.is_dir():
                username = (path / "username").read_text(encoding="utf-8").strip()
                password = (path / "password").read_text(encoding="utf-8").strip()
                if not password:
                    raise SecretUnresolvedError(
                        "Datasource secret password file is empty",
                        details={"reason": "missing_password", "source": "k8s-file"},
                    )
                return ResolvedSecret(username=username, password=password)
            if path.is_file():
                return _parse_payload(path.read_text(encoding="utf-8"), source="k8s-file")
        except OSError:
            raise SecretUnresolvedError(
                "Datasource secret path cannot be read",
                details={"reason": "unreadable", "source": "k8s-file"},
            ) from None
        raise SecretUnresolvedError(
            "Datasource secret path does not exist",
            details={"reason": "missing_reference", "source": "k8s-file"},
        )


__all__ = ["ENV_PREFIX", "FILE_PREFIX", "SecretResolver"]
