"""ISBN validation and the Open Library lookup (M3.6), against ``httpx.MockTransport``."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.books.isbn_lookup import AnswerCache, IsbnLookup, IsbnLookupUnavailable, parse_isbn
from app.core.config import Settings
from app.core.errors import InvalidError
from app.ingest.isbn import find_isbn, is_valid_isbn, isbn13, normalize_isbn

ISBN13 = "9780306406157"
EDITION = {
    "title": "Wuthering Heights",
    "subtitle": "A Novel",
    "authors": [{"key": "/authors/OL1A"}, {"key": "/authors/OL1A"}, {"key": "../../etc"}],
    "works": [{"key": "/works/OL5W"}],
    "publishers": ["Nhà xuất bản Văn học"],
    "publish_date": "March 3, 2001",
    "languages": [{"key": "/languages/vie"}],
    "covers": [12345],
    "series": ["Kinh điển"],
}
WORK = {
    "description": {"type": "/type/text", "value": "Một câu chuyện tình."},
    "subjects": ["Fiction", "Romance", "Fiction", 42],
}


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def routes(table: dict[str, Any], calls: list[str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request.url.path)
        body = table.get(request.url.path)
        if isinstance(body, httpx.Response):
            return body
        if body is None:
            return httpx.Response(404, json={"error": "notfound"})
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def lookup(transport: httpx.MockTransport, **overrides: Any) -> IsbnLookup:
    return IsbnLookup(settings(**overrides), transport)


OPEN_LIBRARY = {
    f"/isbn/{ISBN13}.json": httpx.Response(
        302, headers={"Location": "https://openlibrary.org/books/OL7M.json"}
    ),
    "/books/OL7M.json": EDITION,
    "/works/OL5W.json": WORK,
    "/authors/OL1A.json": {"name": "Emily Brontë"},
}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-0-306-40615-7", "9780306406157"),
        ("ISBN 0-306-40615-2", "0306406152"),
        ("urn:isbn:9780306406157", "9780306406157"),
        ("080442957X", "080442957X"),
        ("978-0-306-40615-8", None),
        ("0-306-40615-3", None),
        ("12345", None),
    ],
)
def test_normalize_isbn(raw: str, expected: str | None) -> None:
    assert normalize_isbn(raw) == expected


def test_isbn13_and_checksums() -> None:
    assert isbn13("0306406152") == ISBN13
    assert is_valid_isbn(ISBN13) and not is_valid_isbn("9780306406158")
    assert find_isbn(["Bản quyền. ISBN: 978-0-306-40615-7. In tại Hà Nội"]) == ISBN13
    assert find_isbn(["ISBN 978-0-306-40615-8"]) is None
    assert parse_isbn("0-306-40615-2") == ISBN13
    with pytest.raises(InvalidError) as exc:
        parse_isbn("978-0-306-40615-8")
    assert exc.value.code == "invalid_isbn"


async def test_lookup_follows_redirect_and_collects_work_and_authors() -> None:
    calls: list[str] = []
    found = await lookup(routes(OPEN_LIBRARY, calls)).lookup(ISBN13)
    assert found is not None
    assert found.title == "Wuthering Heights: A Novel"
    assert found.authors == ["Emily Brontë"]  # deduplicated; a malformed key is never fetched
    assert found.publisher == "Nhà xuất bản Văn học"
    assert found.published_year == 2001
    assert found.language == "vi"
    assert found.description == "Một câu chuyện tình."
    assert found.series == "Kinh điển"
    assert found.tags == ["Fiction", "Romance"]
    assert found.cover_url == "https://covers.openlibrary.org/b/id/12345-L.jpg"
    assert found.source_url == f"https://openlibrary.org/isbn/{ISBN13}"
    assert "/etc.json" not in " ".join(calls)


async def test_work_authors_when_the_edition_has_none() -> None:
    table = dict(OPEN_LIBRARY)
    table["/books/OL7M.json"] = {**EDITION, "authors": []}
    table["/works/OL5W.json"] = {**WORK, "authors": [{"author": {"key": "/authors/OL1A"}}]}
    found = await lookup(routes(table)).lookup(ISBN13)
    assert found is not None and found.authors == ["Emily Brontë"]


async def test_answers_are_cached_including_not_found() -> None:
    calls: list[str] = []
    client = lookup(routes(OPEN_LIBRARY, calls))
    assert await client.lookup(ISBN13) is not None
    first = len(calls)
    assert await client.lookup(ISBN13) is not None
    assert len(calls) == first
    assert await client.lookup("9781234567897") is None
    assert await client.lookup("9781234567897") is None
    assert calls.count("/isbn/9781234567897.json") == 1


async def test_cache_expires_and_is_bounded() -> None:
    cache = AnswerCache(ttl_s=-1, size=10)
    cache.put("a", None)
    assert cache.get("a") == (False, None)
    small = AnswerCache(ttl_s=60, size=2)
    for key in "abc":
        small.put(key, None)
    assert list(small.entries) == ["b", "c"]


@pytest.mark.parametrize(
    "failure",
    [
        lambda r: httpx.Response(503),
        lambda r: httpx.Response(200, content=b"not json"),
        lambda r: httpx.Response(200, json=["a list"]),
        lambda r: httpx.Response(200, content=b"{" + b" " * (2 * 1024 * 1024) + b"}"),
        lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("slow", request=r)),
    ],
    ids=["5xx", "not-json", "not-object", "too-large", "timeout"],
)
async def test_failures_are_503_and_not_cached(
    failure: Callable[[httpx.Request], httpx.Response],
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return failure(request)

    client = lookup(httpx.MockTransport(handler))
    for _ in range(2):
        with pytest.raises(IsbnLookupUnavailable) as exc:
            await client.lookup(ISBN13)
        assert exc.value.code == "isbn_lookup_unavailable"
    assert calls == 2


async def test_redirect_loops_are_bounded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": str(request.url) + "x"})

    with pytest.raises(IsbnLookupUnavailable):
        await lookup(httpx.MockTransport(handler)).lookup(ISBN13)


async def test_disabled_by_empty_base_url() -> None:
    client = lookup(routes(OPEN_LIBRARY), isbn_lookup_base_url="")
    with pytest.raises(IsbnLookupUnavailable) as exc:
        await client.lookup(ISBN13)
    assert exc.value.code == "isbn_lookup_disabled"


async def test_hostile_field_types_are_ignored() -> None:
    table = dict(OPEN_LIBRARY)
    table["/books/OL7M.json"] = {
        "title": {"nested": True},
        "authors": "not a list",
        "works": [{"key": "/works/OL5W"}],
        "publishers": [None],
        "publish_date": 1999,
        "languages": [{"key": 5}],
        "covers": ["../x"],
        "description": "x" * 50_000,
    }
    table["/works/OL5W.json"] = {"subjects": "Fiction", "authors": [{"author": "bad"}]}
    found = await lookup(routes(table)).lookup(ISBN13)
    assert found is not None
    assert (found.title, found.authors, found.publisher, found.cover_url) == (None, [], None, None)
    assert found.description is not None and len(found.description) == 20_000
    assert found.tags == [] and found.language is None and found.published_year is None
    json.dumps(found.__dict__)  # JSON-safe
