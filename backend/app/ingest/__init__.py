"""Book ingest: format sniffing, EPUB metadata and chapter extraction (pure, no I/O)."""

from app.ingest.epub import parse_epub
from app.ingest.errors import IngestError
from app.ingest.model import Block, BookMetadata, Cover, ParsedBook, ParsedChapter
from app.ingest.sniff import sniff_format

__all__ = [
    "Block",
    "BookMetadata",
    "Cover",
    "IngestError",
    "ParsedBook",
    "ParsedChapter",
    "parse_epub",
    "sniff_format",
]
