"""Real-world EPUB corpus: parser robustness and Vietnamese normalization sanity per book.

Hard assertions are structural invariants (parse result, non-empty chapters and titles,
coverage of the visible text, ``max_chars``, no punctuation-only segments, no digit left in
Vietnamese TTS text). Heuristic findings (front-matter-looking chapters, Roman numerals left in
headings, built-in abbreviations left in TTS text) are reported in the summary and in
``.cache/corpus-report.json`` instead of failing.
"""

from __future__ import annotations

import pytest

from app.ingest import IngestError
from tests.corpus import corpus

pytestmark = pytest.mark.corpus

BOOK_IDS = [book.id for book in corpus.manifest()]


@pytest.fixture
def book(book_id: str) -> corpus.CorpusBook:
    entry = corpus.book_by_id(book_id)
    if not entry.path.exists():
        pytest.skip(f"{book_id} not downloaded; run `python -I tests/corpus/fetch.py`")
    return entry


def _parsed_ok(book: corpus.CorpusBook):  # type: ignore[no-untyped-def]
    result = corpus.parsed(book.id)
    if book.expect != "ok":
        pytest.skip(f"{book.id} is expected to fail ingest")
    assert result.book is not None, f"parse_epub failed: {result.error}"
    return result.book


@pytest.mark.parametrize("book_id", BOOK_IDS)
def test_parse(book: corpus.CorpusBook) -> None:
    result = corpus.parsed(book.id)
    if book.expect == "ok":
        assert result.error is None, f"IngestError: {result.error}"
        assert result.book is not None and result.book.chapters
    else:
        assert isinstance(result.error, IngestError)
        assert str(result.error)  # a human-readable reason


@pytest.mark.parametrize("book_id", BOOK_IDS)
def test_metadata(book: corpus.CorpusBook) -> None:
    meta = _parsed_ok(book).metadata
    assert meta.title.strip()
    assert meta.title != f"{book.id}"  # came from the package, not from the file name
    assert meta.authors and all(a.strip() for a in meta.authors)
    assert meta.language is not None
    assert meta.language.lower().replace("_", "-").split("-")[0] == book.language


@pytest.mark.parametrize("book_id", BOOK_IDS)
def test_chapters(book: corpus.CorpusBook) -> None:
    parsed = _parsed_ok(book)
    assert [c.idx for c in parsed.chapters] == list(range(len(parsed.chapters)))
    for chapter in parsed.chapters:
        assert chapter.title.strip(), f"chapter {chapter.idx} has no title"
        assert chapter.blocks, f"chapter {chapter.idx} {chapter.title!r} is empty"
        assert all(block.text.strip() for block in chapter.blocks)
        assert chapter.char_count > 0
    # Front-matter-looking chapters are only reported (see the corpus summary), but a book
    # made only of them is a parser failure.
    assert len(corpus.noise_chapters(parsed)) < len(parsed.chapters)


@pytest.mark.parametrize("book_id", BOOK_IDS)
def test_text_coverage(book: corpus.CorpusBook) -> None:
    _parsed_ok(book)
    ours, ref = corpus.coverage(book.id)
    assert ref > 0
    ratio = ours / ref
    assert ratio >= corpus.MIN_COVERAGE, (
        f"chapters hold {ours} letters, reference extraction {ref} ({ratio:.1%})"
    )
    # More text than the book has means chapters overlap (content read twice).
    assert ratio <= corpus.MAX_COVERAGE, f"chapters hold {ratio:.1%} of the reference text"


@pytest.mark.parametrize("book_id", BOOK_IDS)
def test_segments(book: corpus.CorpusBook) -> None:
    _parsed_ok(book)
    result = corpus.segmented(book.id)
    segments = result.all
    assert segments
    for chapter in result.chapters:
        assert [s.idx for s in chapter] == list(range(len(chapter)))
    too_long = [s.text_tts for s in segments if len(s.text_tts) > result.max_chars]
    assert not too_long, too_long[:3]
    no_speech = [s for s in segments if not any(ch.isalnum() for ch in s.text_tts)]
    assert not no_speech, no_speech[:3]
    punct_only = [
        s.text_display
        for s in segments
        if s.text_display and not any(ch.isalnum() for ch in s.text_display)
    ]
    assert not punct_only, punct_only[:3]


@pytest.mark.parametrize("book_id", [b.id for b in corpus.manifest() if b.vietnamese])
def test_vietnamese_tts_has_no_digits(book: corpus.CorpusBook) -> None:
    _parsed_ok(book)
    leftovers = corpus.tts_leftovers(corpus.segmented(book.id).all)
    # Roman numerals and abbreviations are heuristics: reported in the summary, not asserted.
    assert not leftovers.digits, leftovers.digits[:5]
