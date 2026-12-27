import unicodedata
import uuid
from typing import Annotated, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

MAX_TERM_CHARS = 100
MAX_SPOKEN_CHARS = 300
MAX_ENTRIES = 2000

Term = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TERM_CHARS)
]
Spoken = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_SPOKEN_CHARS)]


class LexiconEntry(BaseModel):
    term: Term = Field(description="Text to replace (case-sensitive, whole words)")
    spoken: Spoken = Field(description="How to read it")


class LexiconPut(BaseModel):
    book_id: uuid.UUID | None = Field(
        default=None, description="Book whose own entries are replaced; null = global entries"
    )
    entries: list[LexiconEntry] = Field(max_length=MAX_ENTRIES)

    @model_validator(mode="after")
    def _unique_terms(self) -> Self:
        seen: set[str] = set()
        for entry in self.entries:
            key = unicodedata.normalize("NFC", entry.term)
            if key in seen:
                raise ValueError(f"duplicate term: {entry.term!r}")
            seen.add(key)
        return self


class LexiconOut(BaseModel):
    book_id: uuid.UUID | None
    entries: list[LexiconEntry]


class LexiconPutResponse(LexiconOut):
    books_queued: int = Field(
        description="Books queued for a background resegment; a ``book_resegmented`` event "
        "follows for each, then affected rendered chapters are re-rendered"
    )
