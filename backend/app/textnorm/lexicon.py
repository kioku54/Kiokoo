"""Pronunciation lexicon: ``term`` → ``spoken`` replacements.

Matching rules:

* leftmost-longest: at a given position the longest term wins (``TP.HCM`` before ``TP.``);
* word-boundary aware: if a term starts (ends) with a word character, the character before
  (after) the match must not be a word character. Word characters are Unicode letters, digits
  and ``_``, so Vietnamese letters with diacritics count (``Lan`` does not match inside ``Lành``).
  Terms starting or ending with punctuation (``v.v.``) have no boundary on that side;
* case-sensitive by default (an entry ``AI`` must not rewrite the Vietnamese word ``ai``);
  pass ``case_sensitive=False`` to match regardless of case;
* a single left-to-right pass: replaced text is never matched again.

Layering: :meth:`Lexicon.merged` builds the effective lexicon of a book from the global entries
then the book's entries; a later entry with the same term (case-folded when case-insensitive)
overrides an earlier one. Terms and spoken forms go through the same Unicode clean-up as the
text so that typographic quotes or NBSPs in either never prevent a match.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.textnorm.unicode import normalize_unicode

_FINGERPRINT_VERSION = "lexicon-v1"


@runtime_checkable
class LexiconEntryLike(Protocol):
    """Anything with ``term`` and ``spoken`` attributes (e.g. a DB row of table ``lexicon``)."""

    term: str
    spoken: str


@dataclass(frozen=True)
class LexiconEntry:
    term: str
    spoken: str


EntryInput = tuple[str, str] | LexiconEntryLike


def _as_pair(entry: EntryInput) -> tuple[str, str]:
    if isinstance(entry, tuple):
        term, spoken = entry
    else:
        term, spoken = entry.term, entry.spoken
    return normalize_unicode(term), normalize_unicode(spoken)


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


class Lexicon:
    """An immutable, compiled set of ``term`` → ``spoken`` replacements."""

    __slots__ = ("_case_sensitive", "_mapping", "_pattern")

    def __init__(self, entries: Iterable[EntryInput] = (), *, case_sensitive: bool = True) -> None:
        self._case_sensitive = case_sensitive
        mapping: dict[str, tuple[str, str]] = {}
        for entry in entries:
            term, spoken = _as_pair(entry)
            if not term:
                continue
            mapping[self._key(term)] = (term, spoken)
        self._mapping = mapping
        self._pattern = self._compile()

    @classmethod
    def merged(
        cls,
        *layers: Iterable[EntryInput],
        case_sensitive: bool = True,
    ) -> Lexicon:
        """Combine layers in order (e.g. global, then book); later layers override earlier."""
        return cls((entry for layer in layers for entry in layer), case_sensitive=case_sensitive)

    @property
    def case_sensitive(self) -> bool:
        return self._case_sensitive

    @property
    def entries(self) -> tuple[LexiconEntry, ...]:
        """Effective entries sorted by term (deterministic)."""
        pairs = sorted(self._mapping.values())
        return tuple(LexiconEntry(term, spoken) for term, spoken in pairs)

    def __len__(self) -> int:
        return len(self._mapping)

    def __bool__(self) -> bool:
        return bool(self._mapping)

    def __repr__(self) -> str:
        return f"Lexicon({len(self)} entries, case_sensitive={self._case_sensitive})"

    def _key(self, term: str) -> str:
        return term if self._case_sensitive else term.casefold()

    def _compile(self) -> re.Pattern[str] | None:
        if not self._mapping:
            return None
        terms = sorted((term for term, _ in self._mapping.values()), key=lambda t: (-len(t), t))
        alternatives = []
        for term in terms:
            piece = re.escape(term)
            if _is_word_char(term[0]):
                piece = r"(?<!\w)" + piece
            if _is_word_char(term[-1]):
                piece += r"(?!\w)"
            alternatives.append(piece)
        flags = 0 if self._case_sensitive else re.IGNORECASE
        return re.compile("|".join(alternatives), flags)

    def _replace(self, match: re.Match[str]) -> str:
        found = self._mapping.get(self._key(match.group(0)))
        return match.group(0) if found is None else found[1]

    def apply(self, text: str) -> str:
        """Replace every lexicon term in ``text`` with its spoken form."""
        if self._pattern is None:
            return text
        return self._pattern.sub(self._replace, text)

    def fingerprint(self) -> str:
        """Stable sha256 of the effective entries; changes iff the replacements change."""
        payload = json.dumps(
            [
                _FINGERPRINT_VERSION,
                self._case_sensitive,
                [list(e) for e in sorted(self._mapping.values())],
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


EMPTY_LEXICON = Lexicon()
