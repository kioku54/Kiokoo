"""Unicode clean-up shared by the display text and the TTS text.

Steps (in order):

1. NFC composition (Vietnamese letters become single precomposed code points).
2. Zero-width characters and soft hyphens are removed.
3. Typographic quotes become ASCII ``"`` / ``'``; em dash, horizontal bar and figure dash
   become the en dash ``–`` (the canonical "punctuation dash"); minus sign and Unicode
   hyphens become ``-``; the ellipsis character becomes ``...``.
4. Every kind of whitespace (including newlines and NBSP) collapses to a single space and the
   result is stripped.
"""

from __future__ import annotations

import re
import unicodedata

_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e"

_CHAR_MAP: dict[int, str | None] = {ord(c): None for c in _ZERO_WIDTH}
_CHAR_MAP.update(
    {
        ord("\u201c"): '"',  # “
        ord("\u201d"): '"',  # ”
        ord("\u201e"): '"',  # „
        ord("\u201f"): '"',  # ‟
        ord("\u00ab"): '"',  # «
        ord("\u00bb"): '"',  # »
        ord("\u2033"): '"',  # ″
        ord("\u2018"): "'",  # ‘
        ord("\u2019"): "'",  # ’
        ord("\u201a"): "'",  # ‚
        ord("\u201b"): "'",  # ‛
        ord("\u2032"): "'",  # ′
        ord("\u2014"): "\u2013",  # — em dash -> en dash
        ord("\u2015"): "\u2013",  # ― horizontal bar -> en dash
        ord("\u2012"): "\u2013",  # ‒ figure dash -> en dash
        ord("\u2212"): "-",  # − minus sign
        ord("\u2010"): "-",  # ‐ hyphen
        ord("\u2011"): "-",  # ‑ non-breaking hyphen
        ord("\u2044"): "/",  # ⁄ fraction slash
        ord("\u2026"): "...",  # … ellipsis
    }
)

_SPACED_ELLIPSIS = re.compile(r"\.(?: \.){2,}")
_LONG_DOTS = re.compile(r"\.{4,}")
_WHITESPACE = re.compile(r"\s+")


def collapse_whitespace(text: str) -> str:
    """Collapse every whitespace run to one ASCII space and strip both ends."""
    return _WHITESPACE.sub(" ", text).strip()


def normalize_unicode(text: str) -> str:
    """Return ``text`` NFC-normalized with canonical punctuation and whitespace."""
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_CHAR_MAP)
    text = _SPACED_ELLIPSIS.sub("...", text)
    text = _LONG_DOTS.sub("...", text)
    return collapse_whitespace(text)
