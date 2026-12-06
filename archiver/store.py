"""Write-once storage: S3 (with Object Lock on the bucket) or a local folder for dry runs."""
from __future__ import annotations

import base64
from pathlib import Path

from botocore.exceptions import ClientError

from . import config


class AlreadyExists(Exception):
    """The key is already present; nothing was overwritten."""


def b64_sha256(hex_digest: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_digest)).decode("ascii")


class S3Store:
    def __init__(self, bucket: str, client):
        self.bucket = bucket
        self.client = client

    def put(self, key: str, body: bytes | Path, sha256_hex: str, content_type: str) -> dict:
        """PutObject with If-None-Match: * (never overwrites) and a SHA-256 checksum that S3 verifies on
        arrival. The bucket's default Object Lock retention applies automatically."""
        data = body.read_bytes() if isinstance(body, Path) else body
        try:
            r = self.client.put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType=content_type,
                StorageClass=config.STORAGE_CLASS, ChecksumAlgorithm="SHA256",
                ChecksumSHA256=b64_sha256(sha256_hex), IfNoneMatch="*",
            )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("PreconditionFailed", "ConditionalRequestConflict") or status in (409, 412):
                raise AlreadyExists(f"s3://{self.bucket}/{key}") from e
            raise
        return {"key": key, "version_id": r.get("VersionId"), "etag": r.get("ETag", "").strip('"'),
                "checksum_sha256": r.get("ChecksumSHA256"), "storage_class": config.STORAGE_CLASS}

    def uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{key}"


class LocalStore:
    """Same contract as S3Store, writing into a folder. Used by --dry-run and tests."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.bucket = f"local:{self.root}"

    def put(self, key: str, body: bytes | Path, sha256_hex: str, content_type: str) -> dict:
        dest = self.root / key
        if dest.exists():
            raise AlreadyExists(str(dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = body.read_bytes() if isinstance(body, Path) else body
        dest.write_bytes(data)
        return {"key": key, "version_id": None, "etag": None, "checksum_sha256": b64_sha256(sha256_hex),
                "storage_class": "LOCAL"}

    def uri(self, key: str) -> str:
        return str(self.root / key)
