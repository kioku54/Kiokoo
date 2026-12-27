"""Suggest-only book metadata from Open Library by ISBN (M3.6, architecture Part I §3.1).

``GET {base}/isbn/{isbn}.json`` gives the edition (Open Library redirects it to
``/books/OL…M.json``); its authors (``/authors/OL…A.json``) and, when the edition lacks them,
its work's authors, description and subjects are fetched too. The result is never written to
the book: the app shows it and applies what the user accepts with ``PATCH /books/{id}``, so
the field names match ``BookUpdate``.

Hardening: the base URL comes from settings (empty = disabled), short timeouts, at most a few
redirects, responses capped in size, every field type-checked and clipped (the response is
untrusted input), and only Open Library keys of the expected shape are followed. Answers
(including "not found") are cached in memory; failures are not.
"""

import asyncio
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import DomainError, InvalidError
from app.core.logging import get_logger
from app.ingest.html_text import normalize_text
from app.ingest.isbn import isbn13, normalize_isbn

log = get_logger(__name__)

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_REDIRECTS = 3
MAX_AUTHORS = 10
USER_AGENT = "Kioku/1.0 (personal audiobook server)"
_KEY_RE = re.compile(r"^/(?:authors|works)/OL\d{1,12}[AW]$")
_YEAR_RE = re.compile(r"(?<!\d)(1[0-9]{3}|20[0-9]{2})(?!\d)")
# MARC language codes Open Library uses → BCP 47.
_LANGUAGES = {
    "vie": "vi",
    "eng": "en",
    "fre": "fr",
    "ger": "de",
    "spa": "es",
    "ita": "it",
    "rus": "ru",
    "chi": "zh",
    "jpn": "ja",
    "kor": "ko",
    "por": "pt",
    "tha": "th",
}
# Same limits as BookUpdate, so a suggestion can always be applied as-is.
_MAX_TEXT = 500
_MAX_DESCRIPTION = 20_000
_MAX_TAGS = 100


class IsbnLookupUnavailable(DomainError):
    status_code = 503


@dataclass(frozen=True)
class IsbnSuggestion:
    isbn: str  # ISBN-13
    title: str | None
    authors: list[str]
    publisher: str | None
    published_year: int | None
    language: str | None
    description: str | None
    series: str | None
    tags: list[str]
    cover_url: str | None
    source_url: str


@dataclass
class AnswerCache:
    ttl_s: float
    size: int
    entries: OrderedDict[str, tuple[float, IsbnSuggestion | None]] = field(
        default_factory=OrderedDict
    )

    def get(self, key: str) -> tuple[bool, IsbnSuggestion | None]:
        hit = self.entries.get(key)
        if hit is None or hit[0] < time.monotonic():
            self.entries.pop(key, None)
            return False, None
        self.entries.move_to_end(key)
        return True, hit[1]

    def put(self, key: str, value: IsbnSuggestion | None) -> None:
        if self.size <= 0:
            return
        self.entries[key] = (time.monotonic() + self.ttl_s, value)
        self.entries.move_to_end(key)
        while len(self.entries) > self.size:
            self.entries.popitem(last=False)


def parse_isbn(raw: str) -> str:
    """A user-entered or extracted ISBN → normalised ISBN-13; 422 ``invalid_isbn`` if the
    format or checksum is wrong."""
    isbn = normalize_isbn(raw)
    if isbn is None:
        raise InvalidError("invalid_isbn", "not a valid ISBN-10 or ISBN-13 (checksum)")
    return isbn13(isbn)


def _text(value: Any, limit: int = _MAX_TEXT) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")  # Open Library "text" objects: {"type": ..., "value": ...}
    if not isinstance(value, str):
        return None
    text = normalize_text(value)
    return text[:limit] if text else None


def _keys(items: Any, inner: str | None = None) -> list[str]:
    """``[{"key": "/authors/OL1A"}]`` or ``[{"author": {"key": ...}}]`` → valid keys."""
    keys: list[str] = []
    if not isinstance(items, list):
        return keys
    for item in items[:MAX_AUTHORS]:
        if inner is not None and isinstance(item, dict):
            item = item.get(inner)
        key = item.get("key") if isinstance(item, dict) else None
        if isinstance(key, str) and _KEY_RE.match(key) and key not in keys:
            keys.append(key)
    return keys


class IsbnLookup:
    """Open Library client with an in-memory answer cache (one per process)."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        cache: "AnswerCache | None" = None,
    ) -> None:
        self.base_url = settings.isbn_lookup_base_url.rstrip("/")
        self.covers_url = settings.isbn_lookup_covers_url.rstrip("/")
        self.timeout_s = settings.isbn_lookup_timeout_s
        self.transport = transport
        self.cache = cache or AnswerCache(
            settings.isbn_lookup_cache_ttl_s, settings.isbn_lookup_cache_size
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    async def lookup(self, isbn: str) -> IsbnSuggestion | None:
        """Suggestion for a normalised ISBN-13; None if Open Library does not know it."""
        if not self.enabled:
            raise IsbnLookupUnavailable("isbn_lookup_disabled", "ISBN lookup is turned off")
        hit, cached = self.cache.get(isbn)
        if hit:
            return cached
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout_s,
                transport=self.transport,
                follow_redirects=True,
                max_redirects=MAX_REDIRECTS,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            ) as client:
                result = await self._fetch(client, isbn)
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("isbn_lookup.failed", isbn=isbn, error=type(exc).__name__)
            raise IsbnLookupUnavailable(
                "isbn_lookup_unavailable", "Open Library could not be reached; try again later"
            ) from exc
        self.cache.put(isbn, result)
        return result

    async def _get_json(self, client: httpx.AsyncClient, path: str) -> dict[str, Any] | None:
        async with client.stream("GET", path) as resp:
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                raise httpx.HTTPStatusError(
                    f"status {resp.status_code}", request=resp.request, response=resp
                )
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError("response too large")
        data = httpx.Response(200, content=bytes(body)).json()
        if not isinstance(data, dict):
            raise ValueError("unexpected JSON")
        return data

    async def _names(self, client: httpx.AsyncClient, keys: list[str]) -> list[str]:
        async def name(key: str) -> str | None:
            author = await self._get_json(client, f"{key}.json")
            return _text(author.get("name") or author.get("personal_name")) if author else None

        names = await asyncio.gather(*(name(key) for key in keys))
        return [n for n in dict.fromkeys(names) if n]

    async def _fetch(self, client: httpx.AsyncClient, isbn: str) -> IsbnSuggestion | None:
        edition = await self._get_json(client, f"/isbn/{isbn}.json")
        if edition is None:
            return None
        work_keys = _keys(edition.get("works"))
        work = await self._get_json(client, f"{work_keys[0]}.json") if work_keys else None
        author_keys = _keys(edition.get("authors"))
        if not author_keys and work:
            author_keys = _keys(work.get("authors"), inner="author")
        authors = await self._names(client, author_keys)

        title = _text(edition.get("title"))
        subtitle = _text(edition.get("subtitle"))
        if title and subtitle:
            title = f"{title}: {subtitle}"[:_MAX_TEXT]
        publishers = edition.get("publishers")
        publisher = _text(publishers[0]) if isinstance(publishers, list) and publishers else None
        date = _text(edition.get("publish_date"))
        year_match = _YEAR_RE.search(date or "")
        language = _language(edition.get("languages"))
        description = _text(edition.get("description"), _MAX_DESCRIPTION) or (
            _text(work.get("description"), _MAX_DESCRIPTION) if work else None
        )
        series_raw = edition.get("series")
        series = _text(series_raw[0]) if isinstance(series_raw, list) and series_raw else None
        subjects = (work or {}).get("subjects") or edition.get("subjects")
        if not isinstance(subjects, list):
            subjects = []
        tags = [t for t in map(_text, subjects[:_MAX_TAGS]) if t]
        covers = edition.get("covers")
        cover_id = covers[0] if isinstance(covers, list) and covers else None
        cover_url = (
            f"{self.covers_url}/b/id/{cover_id}-L.jpg"
            if isinstance(cover_id, int) and cover_id > 0 and self.covers_url
            else None
        )
        return IsbnSuggestion(
            isbn=isbn,
            title=title,
            authors=authors,
            publisher=publisher,
            published_year=int(year_match.group(1)) if year_match else None,
            language=language,
            description=description,
            series=series,
            tags=list(dict.fromkeys(tags)),
            cover_url=cover_url,
            source_url=f"{self.base_url}/isbn/{isbn}",
        )


def _language(items: Any) -> str | None:
    """``[{"key": "/languages/vie"}]`` → ``"vi"``."""
    if not isinstance(items, list):
        return None
    for item in items[:10]:
        key = item.get("key") if isinstance(item, dict) else None
        if isinstance(key, str) and key.startswith("/languages/"):
            code = _LANGUAGES.get(key.removeprefix("/languages/"))
            if code:
                return code
    return None


_shared_cache: AnswerCache | None = None


def shared_cache(settings: Settings) -> AnswerCache:
    """The process-wide answer cache (sized by the first settings that ask for it)."""
    global _shared_cache
    if _shared_cache is None:
        _shared_cache = AnswerCache(
            settings.isbn_lookup_cache_ttl_s, settings.isbn_lookup_cache_size
        )
    return _shared_cache


def clear_shared_cache() -> None:
    global _shared_cache
    _shared_cache = None
