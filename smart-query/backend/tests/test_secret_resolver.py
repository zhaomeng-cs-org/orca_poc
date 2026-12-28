"""SecretResolver: env and k8s-file sources, structured failures, no leakage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.core.errors import SecretUnresolvedError
from app.datasources.secret import SecretResolver

SECRET_VALUE = "Sup3rSecretValue!"


def test_env_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "SMQ_TEST_DS_SECRET",
        json.dumps({"username": "smq", "password": SECRET_VALUE}),
    )
    secret = SecretResolver().resolve("env:SMQ_TEST_DS_SECRET")
    assert secret.username == "smq"
    assert secret.password == SECRET_VALUE
    assert SECRET_VALUE not in repr(secret)


def test_env_user_password_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMQ_TEST_DS_SECRET", f"smq:{SECRET_VALUE}")
    secret = SecretResolver().resolve("env:SMQ_TEST_DS_SECRET")
    assert secret.username == "smq"
    assert secret.password == SECRET_VALUE


def test_env_missing_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMQ_TEST_DS_SECRET", raising=False)
    with pytest.raises(SecretUnresolvedError) as caught:
        SecretResolver().resolve("env:SMQ_TEST_DS_SECRET")
    assert caught.value.code == "SMQ-DS-004"
    assert caught.value.details["reason"] == "missing_reference"
    assert "SMQ_TEST_DS_SECRET" not in caught.value.message


def test_env_invalid_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMQ_TEST_DS_SECRET", "not-json-and-no-colon")
    with pytest.raises(SecretUnresolvedError) as caught:
        SecretResolver().resolve("env:SMQ_TEST_DS_SECRET")
    assert caught.value.details["reason"] == "invalid_payload"


def test_unsupported_scheme() -> None:
    with pytest.raises(SecretUnresolvedError) as caught:
        SecretResolver().resolve("plaintext:whatever")
    assert caught.value.details["reason"] == "unsupported_scheme"
    assert "whatever" not in caught.value.message


def test_k8s_file_json(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret.json"
    secret_file.write_text(
        json.dumps({"username": "doris", "password": SECRET_VALUE}), encoding="utf-8"
    )
    secret = SecretResolver().resolve(f"k8s-file:{secret_file}")
    assert secret.username == "doris"
    assert secret.password == SECRET_VALUE


def test_k8s_directory(tmp_path: Path) -> None:
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    (secret_dir / "username").write_text("doris\n", encoding="utf-8")
    (secret_dir / "password").write_text(SECRET_VALUE + "\n", encoding="utf-8")
    secret = SecretResolver().resolve(f"k8s-file:{secret_dir}")
    assert secret.username == "doris"
    assert secret.password == SECRET_VALUE


def test_k8s_missing_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    with pytest.raises(SecretUnresolvedError) as caught:
        SecretResolver().resolve(f"k8s-file:{missing}")
    assert caught.value.details["reason"] == "missing_reference"
    assert str(missing) not in caught.value.message


def test_k8s_unreadable_directory(tmp_path: Path) -> None:
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    with pytest.raises(SecretUnresolvedError) as caught:
        SecretResolver().resolve(f"k8s-file:{secret_dir}")
    assert caught.value.details["reason"] == "unreadable"
