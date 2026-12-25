"""Removal of leftover footnote markers.

Removed markers:

* bracketed numbers or asterisks: ``[1]``, ``[23]``, ``[*]``, ``{4}``;
* parenthesised asterisks: ``(*)``, ``(**)``, also with inner spaces (``( * )``, ``[ 1 ]``);
* superscript digits: ``¹²³`` (except ``²``/``³`` right after a length unit such as ``m²``,
  ``km²``, ``cm³``);
* asterisks, daggers and double daggers glued to the end of a word: ``Hà Nội*``, ``tên†``.

Whitespace in front of a marker is removed with it, so ``"câu [1], tiếp"`` becomes
``"câu, tiếp"``. Plain parenthesised numbers such as ``(1)`` are kept because they are often
list items.
"""

from __future__ import annotations

import re

from app.textnorm.unicode import collapse_whitespace

_BRACKETED = re.compile(r"\s*(?:\[\s?(?:\d{1,3}|\*{1,3})\s?\]|\{\d{1,3}\}|\(\s?\*{1,3}\s?\))")
_SUPERSCRIPT = re.compile(r"([^\W⁰¹²³⁴⁵⁶⁷⁸⁹]*)([⁰¹²³⁴⁵⁶⁷⁸⁹]+)")
_GLUED_MARK = re.compile(r"(?<=[^\W\d_])[*†‡]{1,3}(?=[\s.,;:!?)\"']|$)")
_STANDALONE_DAGGER = re.compile(r"\s*[†‡]+")

_AREA_VOLUME_UNITS = frozenset({"m", "km", "cm", "mm", "dm"})


def _superscript(match: re.Match[str]) -> str:
    word, marks = match.group(1), match.group(2)
    unit = word.lstrip("0123456789")
    if unit in _AREA_VOLUME_UNITS and marks in ("²", "³"):
        return match.group(0)
    return word


def remove_footnote_markers(text: str) -> str:
    """Remove footnote markers from ``text`` and tidy the surrounding whitespace."""
    text = _BRACKETED.sub("", text)
    text = _SUPERSCRIPT.sub(_superscript, text)
    text = _GLUED_MARK.sub("", text)
    text = _STANDALONE_DAGGER.sub("", text)
    return collapse_whitespace(text)
