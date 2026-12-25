"""S3/MinIO object storage.

Two clients share the same credentials:

* ``internal`` talks to MinIO on the Docker network (e.g. ``http://minio:9000``) and is
  used for every read/write the backend performs.
* ``public`` is configured with the public endpoint (e.g. ``https://media.example.com``)
  and is used **only** to sign presigned URLs. SigV4 signatures cover the ``Host`` header,
  so a URL signed for ``minio:9000`` would be rejected when fetched via the public host.
  Presigning is a local computation: the public client never makes network calls.
"""

from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings

_NOT_FOUND_CODES = {"404", "NoSuchKey", "NotFound"}
_DELETE_BATCH = 1000


def _make_client(endpoint: str, access_key: str, secret_key: str, region: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            # Only send/verify checksums when an operation requires it or we ask for it
            # explicitly; keeps presigned URLs free of implicit checksum parameters.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


class Storage:
    def __init__(
        self,
        *,
        internal_endpoint: str,
        public_endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str = "us-east-1",
    ) -> None:
        self.bucket = bucket
        self.internal = _make_client(internal_endpoint, access_key, secret_key, region)
        self.public = _make_client(public_endpoint, access_key, secret_key, region)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Storage":
        return cls(
            internal_endpoint=settings.s3_internal_endpoint,
            public_endpoint=settings.s3_public_endpoint,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key.get_secret_value(),
            bucket=settings.s3_bucket,
            region=settings.s3_region,
        )

    # --- object I/O (internal client) -------------------------------------------------

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> None:
        extra: dict[str, str] = {"ContentType": content_type} if content_type else {}
        self.internal.put_object(Bucket=self.bucket, Key=key, Body=data, **extra)

    def get_bytes(self, key: str) -> bytes:
        resp = self.internal.get_object(Bucket=self.bucket, Key=key)
        return resp["Body"].read()

    def get_bytes_or_none(self, key: str) -> bytes | None:
        """Like :meth:`get_bytes`, but None if the object does not exist."""
        try:
            return self.get_bytes(key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES:
                return None
            raise

    def head(self, key: str, *, checksum: bool = False) -> dict[str, Any] | None:
        """Return the HEAD response metadata, or None if the object does not exist.

        With ``checksum`` the response includes the stored ``ChecksumSHA256`` (base64), if the
        object was uploaded with one.
        """
        extra: dict[str, str] = {"ChecksumMode": "ENABLED"} if checksum else {}
        try:
            return self.internal.head_object(Bucket=self.bucket, Key=key, **extra)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES:
                return None
            raise

    def get_range(self, key: str, start: int, end: int) -> bytes:
        """Bytes ``start..end`` (inclusive) of an object (fewer if it is shorter)."""
        resp = self.internal.get_object(Bucket=self.bucket, Key=key, Range=f"bytes={start}-{end}")
        return resp["Body"].read()

    def delete_keys(self, keys: list[str]) -> None:
        """Delete single objects; missing keys are ignored."""
        for i in range(0, len(keys), _DELETE_BATCH):
            batch = [{"Key": key} for key in keys[i : i + _DELETE_BATCH]]
            self.internal.delete_objects(
                Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True}
            )

    def exists(self, key: str) -> bool:
        return self.head(key) is not None

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object under ``prefix``. Returns the number of objects deleted."""
        if not prefix:
            raise ValueError("refusing to delete with an empty prefix")
        deleted = 0
        paginator = self.internal.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
            for i in range(0, len(keys), _DELETE_BATCH):
                batch = keys[i : i + _DELETE_BATCH]
                self.internal.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True}
                )
                deleted += len(batch)
        return deleted

    # --- presigned URLs (public client) -----------------------------------------------

    def presign_get(self, key: str, expires: int = 3600) -> str:
        return self.public.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=expires,
        )

    def presign_put(
        self,
        key: str,
        expires: int = 3600,
        content_type: str | None = None,
        checksum_sha256_b64: str | None = None,
    ) -> str:
        """Presign a PUT for a single key.

        If ``content_type`` is given, the client must send the same ``Content-Type``.
        If ``checksum_sha256_b64`` (base64 of the raw SHA-256 digest) is given, it is a
        signed header: the client must send ``x-amz-checksum-sha256`` with that value, and
        the server rejects the upload if the body does not match it.
        """
        params: dict[str, str] = {"Bucket": self.bucket, "Key": key}
        if content_type:
            params["ContentType"] = content_type
        if checksum_sha256_b64:
            params["ChecksumSHA256"] = checksum_sha256_b64
        return self.public.generate_presigned_url("put_object", Params=params, ExpiresIn=expires)


@lru_cache
def get_storage() -> Storage:
    return Storage.from_settings(get_settings())
