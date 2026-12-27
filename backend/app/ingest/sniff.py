"""Detect the format of an uploaded book from its bytes (never from the file name)."""

import io
import zipfile
from typing import Literal

BookFormat = Literal["epub", "pdf", "txt"]

EPUB_MIMETYPE = b"application/epub+zip"
_TEXT_PROBE_BYTES = 64 * 1024
_TEXT_CONTROLS = frozenset(b"\t\n\r\f\x1a")  # \x1a: DOS end-of-file marker


def sniff_format(data: bytes) -> BookFormat | None:
    """Return the book format detected from magic bytes, or None if unsupported."""
    if data.startswith(b"PK\x03\x04"):
        return "epub" if _is_epub_zip(data) else None
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if looks_like_text(data):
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


def looks_like_text(data: bytes) -> bool:
    """UTF-8/16/32 text (BOM, or UTF-16 without BOM), or 8-bit text such as windows-1258:
    no NUL bytes and almost no C0 control characters."""
    if not data:
        return False
    if data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return True
    probe = data[:_TEXT_PROBE_BYTES]
    if b"\x00" in probe:
        return _looks_like_utf16(probe)
    # Valid UTF-8 or not (then an 8-bit code page), binary data has many control bytes.
    return _few_controls(probe)


def _few_controls(probe: bytes) -> bool:
    controls = sum(1 for b in probe if b < 0x20 and b not in _TEXT_CONTROLS)
    return controls <= len(probe) // 200


def _looks_like_utf16(probe: bytes) -> bool:
    """UTF-16 without BOM: one byte of every pair is NUL for ASCII-range text."""
    probe = probe[: len(probe) - len(probe) % 2]
    if len(probe) < 4:
        return False
    for high, encoding in ((0, "utf-16-be"), (1, "utf-16-le")):
        zeros, other = probe[high::2], probe[1 - high :: 2]
        if zeros.count(0) >= len(zeros) * 0.6 and other.count(0) == 0:
            try:
                text = probe.decode(encoding)
            except UnicodeDecodeError:
                return False
            return all(ch.isprintable() or ch in "\t\n\r\f" for ch in text)
    return False
