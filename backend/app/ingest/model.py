"""Value objects produced by the ingest stage (architecture Part I §3 stages 2 and 4)."""

from dataclasses import dataclass
from typing import Any, Literal

BlockKind = Literal["heading", "paragraph"]


@dataclass(frozen=True)
class Block:
    """One paragraph-level unit of text, in reading order."""

    kind: BlockKind
    text: str


@dataclass(frozen=True)
class ParsedChapter:
    idx: int  # 0-based order in book
    title: str
    group_title: str | None  # nearest parent TOC entry title, e.g. "Phần I"
    source_href: str  # "Text/ch01.xhtml#c1", relative to the OPF directory
    blocks: tuple[Block, ...]

    @property
    def char_count(self) -> int:
        return sum(len(block.text) for block in self.blocks)


@dataclass(frozen=True)
class Cover:
    data: bytes  # JPEG, longest side <= 1200 px
    media_type: str = "image/jpeg"


@dataclass(frozen=True)
class BookMetadata:
    title: str
    authors: tuple[str, ...]
    language: str | None
    description: str | None  # HTML stripped
    publisher: str | None
    published_year: int | None
    isbn: str | None
    series: str | None
    series_index: float | None
    tags: tuple[str, ...]
    cover: Cover | None

    def to_extracted_json(self) -> dict[str, Any]:
        """JSON-safe snapshot for `books.metadata_extracted` (cover bytes are not included)."""
        return {
            "title": self.title,
            "authors": list(self.authors),
            "language": self.language,
            "description": self.description,
            "publisher": self.publisher,
            "published_year": self.published_year,
            "isbn": self.isbn,
            "series": self.series,
            "series_index": self.series_index,
            "tags": list(self.tags),
            "has_cover": self.cover is not None,
        }


@dataclass(frozen=True)
class ParsedBook:
    metadata: BookMetadata
    chapters: tuple[ParsedChapter, ...]
