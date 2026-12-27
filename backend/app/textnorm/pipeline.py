"""Text normalization pipeline: display text and TTS text.

``normalize_display`` produces ``segments.text_display``: Unicode clean-up and footnote markers
removed, nothing else (the reader sees the book's own wording).

``normalize_for_tts`` produces ``segments.text_tts`` from any text (it re-applies the display
clean-up first, so it is idempotent on display text). Order of the passes:

1. Unicode clean-up (:mod:`unicode`) and footnote markers (:mod:`footnotes`); for Vietnamese,
   look-alike letters are folded too (Latin eth ``Ð`` → ``Đ``, see
   :func:`~app.textnorm.unicode.fold_vietnamese_lookalikes`);
   Hán (CJK) characters are dropped (:mod:`cjk`): a TTS voice for Vietnamese cannot read them;
2. pronunciation lexicon (global + per-book, user entries win over built-ins);
2b. legal document numbers ``51/2001/QH10`` (:mod:`legal`);
3. built-in abbreviations and units (:mod:`abbreviations`);
4. Roman numerals (keyword contexts; heading start when ``heading=True``) (:mod:`roman`);
5. dates and times (:mod:`dates`);
6. currency and percent symbols (:mod:`numbers`);
7. remaining numbers (:mod:`numbers`);
8. final whitespace collapse.

The CJK drop and passes 2b–7 are Vietnamese-specific and only run when ``language`` is
Vietnamese (``vi``, ``vi-VN``…); for other languages only passes 1, 2 and 8 run.

If an abbreviation or lexicon term swallowed the final full stop (``… v.v.``), a ``.`` is put
back so the TTS engine still hears the end of the sentence.
"""

from __future__ import annotations

from app.textnorm.abbreviations import expand_abbreviations
from app.textnorm.cjk import strip_cjk
from app.textnorm.dates import normalize_dates_times
from app.textnorm.footnotes import remove_footnote_markers
from app.textnorm.legal import normalize_legal_numbers
from app.textnorm.lexicon import Lexicon
from app.textnorm.numbers import normalize_currency_percent, normalize_numbers
from app.textnorm.roman import normalize_roman
from app.textnorm.unicode import (
    collapse_whitespace,
    fold_vietnamese_lookalikes,
    normalize_unicode,
)

_TERMINAL = (".", "!", "?", '"', "'", ")", "]")


def is_vietnamese(language: str) -> bool:
    """True for ``vi`` and regional variants such as ``vi-VN`` / ``vi_VN``."""
    return language.strip().lower().replace("_", "-").split("-")[0] == "vi"


def normalize_display(text: str) -> str:
    """Display text: Unicode-normalized with footnote markers removed."""
    return remove_footnote_markers(normalize_unicode(text))


def normalize_for_tts(
    text: str,
    *,
    lexicon: Lexicon,
    language: str = "vi",
    heading: bool = False,
) -> str:
    """Text to send to the TTS engine for ``text`` (see module docstring)."""
    display = normalize_display(text)
    vietnamese = is_vietnamese(language)
    result = strip_cjk(fold_vietnamese_lookalikes(display)) if vietnamese else display
    result = lexicon.apply(result)
    if vietnamese:
        result = normalize_legal_numbers(result)
        result = expand_abbreviations(result)
        result = normalize_roman(result, heading=heading)
        result = normalize_dates_times(result)
        result = normalize_currency_percent(result)
        result = normalize_numbers(result)
    result = collapse_whitespace(result)
    if display.endswith(".") and result and not result.endswith(_TERMINAL):
        result += "."
    return result
