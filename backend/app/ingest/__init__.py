"""Book ingest: format sniffing, EPUB/PDF/TXT metadata and chapter extraction (pure, no I/O)."""

from app.ingest.epub import parse_epub
from app.ingest.errors import IngestError
from app.ingest.model import Block, BookMetadata, Cover, ParsedBook, ParsedChapter
from app.ingest.pdf import parse_pdf
from app.ingest.sniff import BookFormat, sniff_format
from app.ingest.txt import parse_txt

__all__ = [
    "Block",
    "BookFormat",
    "BookMetadata",
    "Cover",
    "IngestError",
    "ParsedBook",
    "ParsedChapter",
    "parse_book_file",
    "parse_epub",
    "parse_pdf",
    "parse_txt",
    "sniff_format",
]

_NAMES = {"epub": "an EPUB", "pdf": "a PDF", "txt": "a text file"}


def parse_book_file(
    data: bytes, *, expected: BookFormat | None = None, filename: str | None = None
) -> ParsedBook:
    """Parse an uploaded book in the format its bytes show. With ``expected`` (the format the
    upload was declared as), a file of another format is refused."""
    detected = sniff_format(data)
    if detected is None:
        raise IngestError("The file is not an EPUB, PDF or text file.", code="unsupported_format")
    if expected is not None and detected != expected:
        raise IngestError(
            "The file's content does not match its extension: expected "
            f"{_NAMES[expected]}, found {_NAMES[detected]}.",
            code="format_mismatch",
        )
    match detected:
        case "epub":
            return parse_epub(data, filename=filename)
        case "pdf":
            return parse_pdf(data, filename=filename)
        case "txt":
            return parse_txt(data, filename=filename)
