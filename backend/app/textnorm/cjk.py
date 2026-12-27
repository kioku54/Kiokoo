"""Hán (CJK) characters in Vietnamese text: never sent to the TTS engine.

Vietnamese books quote Hán characters in two ways (Chinh phụ ngâm, Hoàng Lê nhất thống chí,
Cung oán ngâm khúc in the corpus):

* as a gloss in parentheses after the Vietnamese reading: ``Chinh phụ ngâm (征婦吟)``. The
  parenthesis is dropped with its brackets (the Vietnamese reading is already there);
* anywhere else (a Hán line followed by its translation, a character inside a sentence): the
  CJK characters are dropped, the rest is kept, and :func:`unglossed_cjk` lets the caller log
  a warning, since that text is then shown but not read.

The display text is never changed; only the TTS text is. A segment whose TTS text has nothing
left to read is skipped by the segmenter like any other speechless segment.

"CJK" here means the ideograph blocks (unified, extensions A–G, compatibility), radicals, CJK
symbols and punctuation (``、。「」``), kana and Bopomofo, and the full-width CJK punctuation.
"""

from __future__ import annotations

import re

_CJK_CLASS = (
    "\u2e80-\u2fdf"  # CJK radicals supplement, Kangxi radicals
    "\u2ff0-\u2fff"  # ideographic description characters
    "\u3000-\u303f"  # CJK symbols and punctuation
    "\u3040-\u30ff"  # hiragana, katakana
    "\u3100-\u312f\u31a0-\u31bf"  # bopomofo
    "\u31c0-\u31ef"  # CJK strokes
    "\u3200-\u32ff\u3300-\u33ff"  # enclosed CJK, CJK compatibility
    "\u3400-\u4dbf"  # extension A
    "\u4e00-\u9fff"  # unified ideographs
    "\uf900-\ufaff"  # compatibility ideographs
    "\ufe30-\ufe4f"  # CJK compatibility forms
    "\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"  # full-width punctuation
    "\U00020000-\U0003134f"  # extensions B–G, compatibility supplement
)
_CJK = re.compile(f"[{_CJK_CLASS}]+")
# A parenthesis (ASCII or full-width) holding only CJK, spaces and ASCII punctuation, right
# after a word or closing punctuation: the gloss form.
_GLOSS = re.compile(
    rf"(?<=[\w.,;:!?'\")\]])\s*[(（]\s*[{_CJK_CLASS}][{_CJK_CLASS}\s,.;:'\"-]*[)）]"
)
_SPACES = re.compile(r"\s{2,}")


def has_cjk(text: str) -> bool:
    return _CJK.search(text) is not None


def unglossed_cjk(text: str) -> int:
    """Number of CJK characters in ``text`` outside the ``reading (漢字)`` gloss form."""
    return sum(len(m) for m in _CJK.findall(_GLOSS.sub("", text)))


def strip_cjk(text: str) -> str:
    """``text`` without CJK characters (glosses removed with their parentheses)."""
    if not has_cjk(text):
        return text
    text = _GLOSS.sub("", text)
    text = _CJK.sub(" ", text)
    # Brackets left empty by the removal: "( )", "[]".
    text = re.sub(r"[(（\[]\s*[)）\]]", " ", text)
    return _SPACES.sub(" ", text).strip()
