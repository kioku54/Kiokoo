"""Detect the format of an uploaded book from its bytes (never from the file name)."""

import io
import zipfile
from typing import Literal

BookFormat = Literal["epub", "pdf", "txt"]

EPUB_MIMETYPE = b"application/epub+zip"
_TEXT_PROBE_BYTES = 64 * 1024


def sniff_format(data: bytes) -> BookFormat | None:
    """Return the book format detected from magic bytes, or None if unsupported."""
    if data.startswith(b"PK\x03\x04"):
        return "epub" if _is_epub_zip(data) else None
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if _looks_like_text(data):
        return "txt"
    return None


def _is_epub_zip(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            try:
                mimetype = zf.read("mimetype")
            except KeyError:
                return False
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        return False
    return mimetype.strip() == EPUB_MIMETYPE


def _looks_like_text(data: bytes) -> bool:
    if not data:
        return False
    if data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return True
    probe = data[:_TEXT_PROBE_BYTES]
    if b"\x00" in probe:
        return False
    try:
        probe.decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character cut by the probe window is fine.
        truncated = len(probe) == _TEXT_PROBE_BYTES and exc.start >= len(probe) - 3
        if not truncated:
            return False
    return True
