"""Object storage for binaries. Local filesystem in development; S3/MinIO when configured.

Keys are generated server-side (never from user filenames), which rules out path traversal.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings
from app.core.exceptions import ConfigurationError, NotFoundError

_KEY_RE = re.compile(r"^[a-z0-9_]+/[a-z0-9_]+$")


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def health(self) -> dict: ...


class LocalObjectStore:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not _KEY_RE.match(key):
            raise ValueError("invalid storage key")
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("storage key escapes root")
        return p

    def put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        p = self._path(key)
        if not p.exists():
            raise NotFoundError("Stored object not found")
        return p.read_bytes()

    def delete(self, key: str) -> None:
        p = self._path(key)
        if p.exists():
            p.unlink()

    def health(self) -> dict:
        return {"backend": "local", "ok": self.root.exists()}


class S3ObjectStore:
    """S3/MinIO adapter. Requires boto3, which is not a default dependency."""

    def __init__(self):
        s = get_settings()
        try:
            import boto3  # type: ignore
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ConfigurationError("S3 storage configured but boto3 is not installed") from exc
        self.bucket = s.s3_bucket
        self.client = boto3.client("s3", endpoint_url=s.s3_endpoint_url, aws_access_key_id=s.s3_access_key_id,
                                   aws_secret_access_key=s.s3_secret_access_key)

    def put(self, key: str, data: bytes, content_type: str) -> None:  # pragma: no cover
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:  # pragma: no cover
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def delete(self, key: str) -> None:  # pragma: no cover
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def health(self) -> dict:  # pragma: no cover
        self.client.head_bucket(Bucket=self.bucket)
        return {"backend": "s3", "ok": True}


_store: ObjectStore | None = None


def get_store() -> ObjectStore:
    global _store
    if _store is None:
        s = get_settings()
        _store = S3ObjectStore() if s.s3_endpoint_url and s.s3_bucket else LocalObjectStore(s.object_storage_dir)
    return _store


def reset_store() -> None:
    global _store
    _store = None
