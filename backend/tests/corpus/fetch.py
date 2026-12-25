"""Download the real-world EPUB corpus listed in ``manifest.toml`` into ``.cache/``.

Usage (from ``backend/``; ``-I`` keeps the interpreter isolated from the cwd and env)::

    python -I tests/corpus/fetch.py                 # fetch missing books, verify pins
    python -I tests/corpus/fetch.py --only vi-tat-den
    python -I tests/corpus/fetch.py --print-hashes  # sha256 of cached files, to update pins

Standard library only. Downloaded files are untrusted data: they are only written to the
cache directory (never executed or imported) and later parsed by the app's ingest code in
tests. A book whose manifest ``sha256`` is set must match it; books from sources that rebuild
the file on every request (WS Export) have no pin, so their first download is kept and its
hash recorded in ``.cache/lock.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import time
import tomllib
import urllib.parse
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.toml"
CACHE = HERE / ".cache"
LOCK = CACHE / "lock.json"

USER_AGENT = "kioku-corpus-fetch/1.0 (EPUB parser test corpus)"
MAX_BYTES = 100 * 1024 * 1024
TIMEOUT_S = 300
POLITE_DELAY_S = 2.0

_META_REFRESH = re.compile(
    rb"""<meta\s+http-equiv=["']refresh["']\s+content=["']\d+;\s*url=([^"']+)["']""",
    re.IGNORECASE,
)


def load_manifest() -> list[dict[str, Any]]:
    with MANIFEST.open("rb") as fh:
        return list(tomllib.load(fh)["book"])


def cache_path(book_id: str) -> Path:
    return CACHE / f"{book_id}.epub"


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _get(url: str) -> tuple[bytes, str]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
        data = response.read(MAX_BYTES + 1)
        content_type = response.headers.get("Content-Type", "")
    if len(data) > MAX_BYTES:
        raise RuntimeError(f"{url}: larger than {MAX_BYTES} bytes")
    return data, content_type


def download(url: str) -> bytes:
    data, content_type = _get(url)
    if not data.startswith(b"PK") and "html" in content_type:
        # Standard Ebooks: a "download started" page whose single meta refresh carries a
        # download token for the same file. Follow only that, only on the same host and path.
        match = _META_REFRESH.search(data)
        if match is None:
            raise RuntimeError(f"{url}: got an HTML page instead of an EPUB")
        target = urllib.parse.urljoin(url, match.group(1).decode("ascii", "replace"))
        src, dst = urllib.parse.urlsplit(url), urllib.parse.urlsplit(target)
        if (src.scheme, src.netloc, src.path) != (dst.scheme, dst.netloc, dst.path):
            raise RuntimeError(f"{url}: refusing meta refresh to {target}")
        data, _ = _get(target)
    if not data.startswith(b"PK\x03\x04"):
        raise RuntimeError(f"{url}: response is not a ZIP/EPUB file")
    return data


def strip_toc(data: bytes) -> bytes:
    """Rebuild an EPUB without its NCX and nav document, so the reader has no TOC."""
    src = zipfile.ZipFile(io.BytesIO(data))
    container = src.read("META-INF/container.xml").decode("utf-8", "replace")
    opf_match = re.search(r'full-path="([^"]+)"', container)
    if opf_match is None:
        raise RuntimeError("strip-toc: no OPF path in container.xml")
    opf_name = opf_match.group(1)
    opf = src.read(opf_name).decode("utf-8")
    opf_dir = opf_name.rsplit("/", 1)[0] + "/" if "/" in opf_name else ""
    dropped: set[str] = set()

    def drop_item(match: re.Match[str]) -> str:
        item = match.group(0)
        is_ncx = "application/x-dtbncx+xml" in item
        is_nav = re.search(r'properties="[^"]*\bnav\b', item) is not None
        if not (is_ncx or is_nav):
            return item
        href = re.search(r'href="([^"]+)"', item)
        if href:
            dropped.add(opf_dir + urllib.parse.unquote(href.group(1)))
        item_id = re.search(r'id="([^"]+)"', item)
        if item_id and is_nav:
            dropped.add("#idref:" + item_id.group(1))
        return ""

    opf = re.sub(r"<item\b[^>]*/>", drop_item, opf)
    opf = re.sub(r'(<spine\b[^>]*?)\s+toc="[^"]*"', r"\1", opf)
    for marker in [d for d in dropped if d.startswith("#idref:")]:
        opf = re.sub(rf'<itemref\b[^>]*idref="{re.escape(marker[7:])}"[^>]*/>', "", opf)
    opf = re.sub(r"<guide>.*?</guide>", "", opf, flags=re.DOTALL)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            if info.filename in dropped:
                continue
            payload = opf.encode("utf-8") if info.filename == opf_name else src.read(info)
            compress = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            dst.writestr(info.filename, payload, compress_type=compress)
    return out.getvalue()


def load_lock() -> dict[str, Any]:
    if LOCK.exists():
        return json.loads(LOCK.read_text("utf-8"))
    return {}


def save_lock(lock: dict[str, Any]) -> None:
    LOCK.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", "utf-8")


def fetch_book(book: dict[str, Any], books: dict[str, dict[str, Any]], lock: dict[str, Any]) -> str:
    book_id = book["id"]
    path = cache_path(book_id)
    pin = book.get("sha256", "")
    if path.exists():
        actual = sha256_of(path.read_bytes())
        if pin and actual != pin:
            return f"MISMATCH cached sha256 {actual} != pinned {pin}"
        if not pin and book_id in lock and lock[book_id]["sha256"] != actual:
            return "MISMATCH cached file differs from lock.json"
        lock.setdefault(book_id, {"sha256": actual, "source": book.get("url", "derived")})
        return "cached"

    if book["source"] == "derived":
        derive = book["derive"]
        parent = books[derive["from"]]
        if not cache_path(parent["id"]).exists():
            fetch_book(parent, books, lock)
        if derive["op"] != "strip-toc":
            raise RuntimeError(f"unknown derive op {derive['op']}")
        data = strip_toc(cache_path(parent["id"]).read_bytes())
    else:
        data = download(book["url"])
        time.sleep(POLITE_DELAY_S)

    actual = sha256_of(data)
    if pin and actual != pin and book["source"] != "derived":
        return f"MISMATCH downloaded sha256 {actual} != pinned {pin} (source rebuilt the file?)"
    path.write_bytes(data)
    lock[book_id] = {
        "sha256": actual,
        "source": book.get("url", "derived"),
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "bytes": len(data),
    }
    return f"fetched {len(data):,} bytes"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the EPUB test corpus.")
    parser.add_argument("--only", action="append", default=[], help="book id (repeatable)")
    parser.add_argument("--print-hashes", action="store_true", help="print cached file hashes")
    args = parser.parse_args(argv)

    CACHE.mkdir(exist_ok=True)
    manifest = load_manifest()
    books = {book["id"]: book for book in manifest}

    if args.print_hashes:
        for book in manifest:
            path = cache_path(book["id"])
            digest = sha256_of(path.read_bytes()) if path.exists() else "(missing)"
            print(f"{book['id']:36} {digest}")
        return 0

    lock = load_lock()
    failures = 0
    for book in manifest:
        if args.only and book["id"] not in args.only:
            continue
        try:
            status = fetch_book(book, books, lock)
        except Exception as exc:  # report and keep going: one dead link must not stop the rest
            status = f"ERROR {type(exc).__name__}: {exc}"
        if status.startswith(("ERROR", "MISMATCH")):
            failures += 1
        print(f"{book['id']:36} {status}", flush=True)
        save_lock(lock)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
