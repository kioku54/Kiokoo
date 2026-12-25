import base64
import hashlib
import uuid

import httpx
import pytest

from app.core.storage import Storage

pytestmark = pytest.mark.integration


def _key(name: str) -> str:
    return f"test/{uuid.uuid4().hex}/{name}"


def _sha256_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_put_get_head_exists(minio_storage: Storage) -> None:
    key = _key("hello.txt")
    assert minio_storage.head(key) is None
    assert not minio_storage.exists(key)

    minio_storage.put_bytes(key, b"hello", content_type="text/plain")

    assert minio_storage.get_bytes(key) == b"hello"
    head = minio_storage.head(key)
    assert head is not None
    assert head["ContentLength"] == 5
    assert head["ContentType"] == "text/plain"
    assert minio_storage.exists(key)


def test_delete_prefix(minio_storage: Storage) -> None:
    prefix = f"test/{uuid.uuid4().hex}/"
    keep = _key("keep.bin")
    for i in range(3):
        minio_storage.put_bytes(f"{prefix}sub/{i}.bin", b"x")
    minio_storage.put_bytes(keep, b"y")

    assert minio_storage.delete_prefix(prefix) == 3
    assert not minio_storage.exists(f"{prefix}sub/0.bin")
    assert minio_storage.exists(keep)
    assert minio_storage.delete_prefix(prefix) == 0


def test_delete_prefix_rejects_empty(minio_storage: Storage) -> None:
    with pytest.raises(ValueError):
        minio_storage.delete_prefix("")


def test_presigned_get(minio_storage: Storage) -> None:
    key = _key("audio.m4a")
    minio_storage.put_bytes(key, b"audio-bytes")

    resp = httpx.get(minio_storage.presign_get(key, expires=60))

    assert resp.status_code == 200
    assert resp.content == b"audio-bytes"


def test_presigned_put_without_checksum(minio_storage: Storage) -> None:
    key = _key("plain.bin")
    url = minio_storage.presign_put(key, content_type="application/octet-stream")

    resp = httpx.put(url, content=b"abc", headers={"Content-Type": "application/octet-stream"})

    assert resp.status_code == 200, resp.text
    assert minio_storage.get_bytes(key) == b"abc"


def test_presigned_put_checksum_accepts_matching_body(minio_storage: Storage) -> None:
    key = _key("source.epub")
    body = b"PK\x03\x04 fake epub"
    checksum = _sha256_b64(body)
    url = minio_storage.presign_put(
        key, content_type="application/epub+zip", checksum_sha256_b64=checksum
    )

    resp = httpx.put(
        url,
        content=body,
        headers={"Content-Type": "application/epub+zip", "x-amz-checksum-sha256": checksum},
    )

    assert resp.status_code == 200, resp.text
    assert minio_storage.get_bytes(key) == body


def test_presigned_put_checksum_rejects_mismatched_body(minio_storage: Storage) -> None:
    key = _key("source.epub")
    checksum = _sha256_b64(b"the real file")
    url = minio_storage.presign_put(key, checksum_sha256_b64=checksum)

    resp = httpx.put(url, content=b"a tampered file", headers={"x-amz-checksum-sha256": checksum})

    assert resp.status_code == 400, resp.text
    assert not minio_storage.exists(key)


def test_presigned_put_checksum_header_is_signed(minio_storage: Storage) -> None:
    """A client cannot swap in a checksum of its own: the header value is signed."""
    key = _key("source.epub")
    body = b"another file"
    url = minio_storage.presign_put(key, checksum_sha256_b64=_sha256_b64(b"the real file"))

    resp = httpx.put(url, content=body, headers={"x-amz-checksum-sha256": _sha256_b64(body)})

    assert resp.status_code == 403, resp.text
    assert not minio_storage.exists(key)
