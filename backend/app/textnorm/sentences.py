"""Sentence splitting for Vietnamese prose.

The default splitter is a deterministic regex scanner. A boundary is a run of ``.``, ``!`` or
``?`` (``...`` included), optionally followed by closing quotes/brackets, then whitespace, and
the next sentence must start with an uppercase letter or a digit (after optional opening
quotes, brackets or a dialogue dash). It does not split:

* inside numbers (``3.5``, ``1.000.000``, ``12,5``): there is no whitespace after the dot;
* after a known abbreviation (``TP.``, ``GS.``, ``PGS.TS.``, ``ThS.``, ``Q.``, ``tr.``,
  ``Mr.``…, see ``NO_SPLIT_ABBREVIATIONS``) or a single-letter initial (``Nguyễn A. Bình``);
* before a lowercase word (``Ồ... thế à``, ``"Đi đi!" anh nói``).

``method="underthesea"`` uses ``underthesea.sent_tokenize`` if that optional package is
installed (it is not a dependency); the regex splitter stays the default.
"""

from __future__ import annotations

import re
from typing import Literal

from app.textnorm.unicode import collapse_whitespace

NO_SPLIT_ABBREVIATIONS: frozenset[str] = frozenset(
    {
        "TP",
        "Tp",
        "GS",
        "PGS",
        "TS",
        "ThS",
        "Ths",
        "BS",
        "KS",
        "Q",
        "P",
        "tr",
        "Nxb",
        "St",
        "Mr",
        "Mrs",
        "Ms",
        "Dr",
        "Prof",
        "No",
        "vol",
        "ed",
        "etc",
    }
)

_BOUNDARY = re.compile(r"[.!?]+[\"')\]]*(?=\s)")
_OPENERS = "\"'([–-"


def _starts_sentence(rest: str) -> bool:
    stripped = rest.lstrip(_OPENERS + " ")
    return bool(stripped) and (stripped[0].isupper() or stripped[0].isdigit())


def _is_abbreviation(text: str, punct_start: int, punct: str) -> bool:
    if punct != ".":
        return False
    word_start = text.rfind(" ", 0, punct_start) + 1
    token = text[word_start:punct_start].lstrip(_OPENERS)
    if not token:
        return False
    last = token.rsplit(".", 1)[-1]
    if token in NO_SPLIT_ABBREVIATIONS or last in NO_SPLIT_ABBREVIATIONS:
        return True
    return len(token) == 1 and token.isupper()


def split_sentences_regex(text: str) -> list[str]:
    """Split ``text`` (one paragraph) into sentences with the regex scanner."""
    text = collapse_whitespace(text)
    if not text:
        return []
    sentences: list[str] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        rest_start = match.end() + 1  # exactly one space after collapse_whitespace
        if rest_start >= len(text) or not _starts_sentence(text[rest_start:]):
            continue
        punct = match.group(0).rstrip("\"')]")
        if _is_abbreviation(text, match.start(), punct):
            continue
        sentences.append(text[start : match.end()])
        start = rest_start
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def split_sentences(text: str, *, method: Literal["regex", "underthesea"] = "regex") -> list[str]:
    """Split one paragraph into sentences (regex by default, deterministic)."""
    if method == "underthesea":
        from underthesea import sent_tokenize  # type: ignore[import-not-found]

        return [s for s in (collapse_whitespace(x) for x in sent_tokenize(text)) if s]
    return split_sentences_regex(text)
