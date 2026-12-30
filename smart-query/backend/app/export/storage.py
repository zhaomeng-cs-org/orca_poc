"""Object storage for exports (S3 API, default MinIO).

The export workflow writes CSV *parts* while pages are fetched and composes the
final object in ``finalize``; the API hands out short-lived presigned URLs that
are re-signed on every poll. Credentials come from ``secret_ref`` through the
same resolver the datasource adapters use (``env:`` / ``k8s-file:``), and are
never logged, stored on the task row, or returned in any response.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

import boto3  # type: ignore[import-untyped]
from botocore.config import Config as BotoConfig  # type: ignore[import-untyped]
from botocore.exceptions import (  # type: ignore[import-untyped]
    BotoCoreError,
    ClientError,
)

from app.core.config import Settings
from app.datasources.secret import SecretResolver

CSV_CONTENT_TYPE = "text/csv; charset=utf-8"


class StorageError(RuntimeError):
    """Retryable storage failure (and, by contract, never carries secrets)."""

    def __init__(self, message: str, *, operation: str, code: str | None = None) -> None:
        self.operation = operation
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    key: str
    size: int


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, *, content_type: str = CSV_CONTENT_TYPE) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def put_file(self, key: str, fileobj: Any) -> None: ...

    async def head(self, key: str) -> ObjectInfo | None: ...

    async def presign(self, key: str, *, expires_in: int | None = None) -> str: ...

    async def delete(self, key: str) -> None: ...


class S3Storage:
    """Thin async wrapper around boto3 (calls run in a worker thread)."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        region: str,
        access_key: str,
        secret_key: str,
        presign_ttl_seconds: int = 900,
        client: Any = None,
    ) -> None:
        self.bucket = bucket
        self.region = region
        self.presign_ttl_seconds = presign_ttl_seconds
        self._bucket_ready = False
        self._bucket_lock = asyncio.Lock()
        self._client = client or boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=BotoConfig(
                signature_version="s3v4",
                # MinIO on a plain HTTP port needs path-style addressing.
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    async def put(self, key: str, data: bytes, *, content_type: str = CSV_CONTENT_TYPE) -> None:
        await self._ensure_bucket()
        await self._call(
            "put_object",
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    async def get(self, key: str) -> bytes:
        response = await self._call("get_object", Bucket=self.bucket, Key=key)
        body = response["Body"]
        try:
            return await asyncio.to_thread(body.read)
        finally:
            body.close()

    async def put_file(self, key: str, fileobj: Any) -> None:
        await self._ensure_bucket()
        try:
            await asyncio.to_thread(
                self._client.upload_fileobj,
                fileobj,
                self.bucket,
                key,
                ExtraArgs={"ContentType": CSV_CONTENT_TYPE},
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(
                f"Object storage upload_fileobj failed: {type(exc).__name__}",
                operation="upload_fileobj",
            ) from exc

    async def head(self, key: str) -> ObjectInfo | None:
        try:
            response = await self._call("head_object", Bucket=self.bucket, Key=key)
        except StorageError as exc:
            if exc.code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return ObjectInfo(key=key, size=int(response.get("ContentLength", 0)))

    async def presign(self, key: str, *, expires_in: int | None = None) -> str:
        ttl = int(expires_in or self.presign_ttl_seconds)
        try:
            return await asyncio.to_thread(
                self._client.generate_presigned_url,
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=ttl,
            )
        except (BotoCoreError, ClientError) as exc:  # pragma: no cover - SDK detail
            raise StorageError("Could not sign a download URL", operation="presign") from exc

    async def delete(self, key: str) -> None:
        await self._call("delete_object", Bucket=self.bucket, Key=key)

    async def _ensure_bucket(self) -> None:
        """Create the bucket on first write (compose has no mc init container).

        Idempotent: HEAD first, create only on 404. Kept lazy so a worker or
        API process can start before object storage is reachable.
        """
        if self._bucket_ready:
            return
        async with self._bucket_lock:
            try:
                await asyncio.to_thread(self._client.head_bucket, Bucket=self.bucket)
            except Exception as exc:
                code = ""
                if isinstance(exc, ClientError):
                    code = str(exc.response.get("Error", {}).get("Code", ""))
                if code not in {"404", "NoSuchBucket", "NotFound"}:
                    raise StorageError(
                        "Object storage bucket check failed",
                        operation="head_bucket",
                        code=code or None,
                    ) from exc
                kwargs: dict[str, Any] = {"Bucket": self.bucket}
                if self.region and self.region != "us-east-1":
                    kwargs["CreateBucketConfiguration"] = {"LocationConstraint": self.region}
                try:
                    await asyncio.to_thread(self._client.create_bucket, **kwargs)
                except Exception as create_exc:
                    raise StorageError(
                        "Object storage bucket could not be created",
                        operation="create_bucket",
                    ) from create_exc
            self._bucket_ready = True

    async def _call(self, operation: str, **kwargs: Any) -> Any:
        method = getattr(self._client, operation)
        try:
            return await asyncio.to_thread(method, **kwargs)
        except (BotoCoreError, ClientError) as exc:
            # Message intentionally excludes credentials and request bodies.
            code = None
            if isinstance(exc, ClientError):
                code = str(exc.response.get("Error", {}).get("Code", "")) or None
            raise StorageError(
                f"Object storage {operation} failed: {type(exc).__name__}",
                operation=operation,
                code=code,
            ) from exc


def build_storage(settings: Settings) -> ObjectStorage:
    """Create the configured storage backend (default S3/MinIO)."""
    if settings.storage_secret_ref is None:
        raise StorageError("Object storage secret_ref is not configured", operation="configure")
    resolved = SecretResolver().resolve(settings.storage_secret_ref)
    return S3Storage(
        bucket=settings.storage_bucket,
        endpoint_url=settings.storage_endpoint_url,
        region=settings.storage_region,
        access_key=resolved.username,
        secret_key=resolved.password,
        presign_ttl_seconds=settings.storage_presign_ttl_seconds,
    )


def export_object_key(*, tenant_id: Any, export_id: Any) -> str:
    """``{tenant}/yyyy-mm/{export_id}.csv`` — the tenant prefix is mandatory."""
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return f"{tenant_id}/{now:%Y-%m}/{export_id}.csv"


def part_key(final_key: str, turn_key: Any, page_no: int) -> str:
    """Idempotency per page: retrying page *n* overwrites the same part object.

    The logical key is ``(turn_id, page_no)``; the export id scopes it so two
    jobs for the same turn never overwrite each other's parts.
    """
    return f"{final_key}.parts/turn-{turn_key}/page-{page_no:05d}.csv"


__all__ = [
    "CSV_CONTENT_TYPE",
    "ObjectInfo",
    "ObjectStorage",
    "S3Storage",
    "StorageError",
    "build_storage",
    "export_object_key",
    "part_key",
]
