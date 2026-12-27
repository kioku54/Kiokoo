"""ISBN-10 / ISBN-13 validation and extraction from free text (copyright pages, PDF info)."""

import re
from collections.abc import Iterable

_ISBN_IN_TEXT_RE = re.compile(
    r"\bISBN(?:-1[03])?[\s:：#]*((?:97[89][\s-]?)?(?:\d[\s-]?){9}[\dXx])\b", re.IGNORECASE
)


def is_valid_isbn(value: str) -> bool:
    """Checksum of a normalised ISBN (digits only, ``X`` allowed as the ISBN-10 check digit)."""
    if re.fullmatch(r"97[89]\d{10}", value):
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(value[:12]))
        return (10 - total % 10) % 10 == int(value[12])
    if re.fullmatch(r"\d{9}[\dX]", value):
        total = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(value))
        return total % 11 == 0
    return False


def normalize_isbn(raw: str) -> str | None:
    """``"978-604-1-08765-4"``, ``"urn:isbn:…"``, ``"ISBN 0-306-40615-2"`` → digits, or None if
    it is not a valid ISBN-10/13."""
    value = re.sub(r"^(?:urn:)?isbn(?:-1[03])?[:\s]*", "", raw.strip(), flags=re.IGNORECASE)
    value = re.sub(r"[\s\-‐‑–]", "", value).upper()
    return value if is_valid_isbn(value) else None


def isbn13(isbn: str) -> str:
    """ISBN-13 form of a valid normalised ISBN."""
    if len(isbn) == 13:
        return isbn
    core = "978" + isbn[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    return core + str((10 - total % 10) % 10)


def find_isbn(texts: Iterable[str]) -> str | None:
    """First valid ISBN written as "ISBN …" in ``texts``."""
    for text in texts:
        for match in _ISBN_IN_TEXT_RE.finditer(text):
            isbn = normalize_isbn(match.group(1))
            if isbn is not None:
                return isbn
    return None
