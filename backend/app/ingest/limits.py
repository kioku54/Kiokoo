"""Resource limits for parsing untrusted EPUBs (security review T3).

An EPUB is a ZIP: a small upload can expand to gigabytes of markup (zip bomb), and the TOC or
spine can make the parser process the same content many times (amplification). These limits
keep one parse within a few hundred MB of memory and bounded CPU time, far above what real
books need, and turn anything beyond them into a clean ``IngestError``.
"""

from app.ingest.errors import IngestError

# Decompressed bytes read from the archive during one parse, counting repeated reads.
MAX_TOTAL_READ_BYTES = 256 * 1024 * 1024
# One (X)HTML / XML document. Real single-file novels are a few MB.
MAX_MARKUP_BYTES = 16 * 1024 * 1024
# Upper bound on elements of one document (counted as "<"): the parsed BeautifulSoup tree
# costs roughly 0.5-1 KB per element.
MAX_MARKUP_TAGS = 1_000_000
# Characters of chapter text in one book (the longest real books are ~5-10 million).
MAX_BOOK_TEXT_CHARS = 20_000_000
# Paragraphs/headings in one book: each becomes at least one segment row and one TTS call
# (a long novel has ~30k; a 5000-chapter web novel ~250k).
MAX_BOOK_BLOCKS = 500_000
# Cover images are decoded in memory before being downscaled to 1200 px.
COVER_MAX_PIXELS = 40_000_000


def check_markup(raw: bytes) -> None:
    """Refuse a markup document too large to parse safely."""
    if len(raw) > MAX_MARKUP_BYTES or raw.count(b"<") > MAX_MARKUP_TAGS:
        raise IngestError("The EPUB contains a document that is too large to read.")
