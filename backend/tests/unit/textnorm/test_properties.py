"""Property-based tests (hypothesis) for text normalization and segmentation."""

import re
from dataclasses import dataclass
from datetime import date

from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st

from app.textnorm import EMPTY_LEXICON, build_segments, normalize_display, normalize_for_tts
from app.textnorm.lexicon import Lexicon
from app.textnorm.unicode import normalize_unicode

DIGIT = re.compile(r"\d")

# Text that looks like book prose: Vietnamese letters, digits, punctuation the normalizers
# react to, assorted whitespace, typographic quotes/dashes and zero-width characters.
_ALPHABET = (
    "aăâbcdđeêghiklmnoôơpqrstuưvxyAĂÂĐÊÔƠƯ"
    "áàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    "0123456789 .,;:!?-–—/%$đ()[]\"'“”‘’…\n\t\u00a0\u200b\u00adIVXLCDMhH"
)
prose = st.text(alphabet=_ALPHABET, max_size=200)
anything = st.text(max_size=200)  # every code point, including surrogates-free garbage
languages = st.sampled_from(["vi", "vi-VN", "en", "fr"])
lexicons = st.sampled_from(
    [
        EMPTY_LEXICON,
        Lexicon([("AI", "ây ai"), ("làng", "thôn")]),
    ]
)

FAST = settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@FAST
@given(text=st.one_of(prose, anything), language=languages, heading=st.booleans(), lex=lexicons)
def test_normalize_for_tts_never_raises_and_is_clean(
    text: str, language: str, heading: bool, lex: Lexicon
) -> None:
    out = normalize_for_tts(text, lexicon=lex, language=language, heading=heading)
    assert isinstance(out, str)
    assert out == out.strip()
    assert "  " not in out and "\n" not in out and "\t" not in out


@FAST
@given(text=st.one_of(prose, anything))
def test_normalize_display_is_idempotent(text: str) -> None:
    once = normalize_display(text)
    assert normalize_display(once) == once
    assert normalize_unicode(once) == once


@FAST
@given(text=prose, language=languages, heading=st.booleans(), lex=lexicons)
def test_tts_of_display_text_equals_tts_of_raw_text(
    text: str, language: str, heading: bool, lex: Lexicon
) -> None:
    """Documented: ``normalize_for_tts`` re-applies the display clean-up first."""
    kwargs = {"lexicon": lex, "language": language, "heading": heading}
    assert normalize_for_tts(normalize_display(text), **kwargs) == normalize_for_tts(text, **kwargs)


@FAST
@given(n=st.integers(min_value=0, max_value=10**15 - 1), prefix=st.sampled_from(["", "-"]))
@example(n=0, prefix="")
@example(n=10**15 - 1, prefix="")
@example(n=1_000_005, prefix="")
def test_pure_numbers_are_spelled_out(n: int, prefix: str) -> None:
    for token in {str(n), f"{n:,}".replace(",", ".")}:
        out = normalize_for_tts(prefix + token, lexicon=EMPTY_LEXICON)
        assert out and not DIGIT.search(out), (token, out)


@FAST
@given(
    d=st.dates(min_value=date(1, 1, 1), max_value=date(9999, 12, 31)), sep=st.sampled_from("/-.")
)
def test_dates_are_spelled_out(d: date, sep: str) -> None:
    for text in (
        f"ngày {d.day}{sep}{d.month}{sep}{d.year:04d}",
        f"{d.year:04d}-{d.month:02d}-{d.day:02d}",
        f"tháng {d.month}/{d.year:04d}",
        f"{d.day}/{d.month}",
    ):
        out = normalize_for_tts(text, lexicon=EMPTY_LEXICON)
        assert not DIGIT.search(out), (text, out)
        assert "tháng" in out, (text, out)


@FAST
@given(
    h=st.integers(0, 23),
    m=st.integers(0, 59),
    style=st.sampled_from(["{h}:{m:02d}", "{h}h{m:02d}"]),
)
def test_times_are_spelled_out(h: int, m: int, style: str) -> None:
    out = normalize_for_tts(style.format(h=h, m=m), lexicon=EMPTY_LEXICON)
    assert not DIGIT.search(out) and "giờ" in out, out


@FAST
@given(text=prose)
def test_vietnamese_tts_text_is_a_fixed_point_once_digits_are_gone(text: str) -> None:
    """The TTS text is meant to be sent as is: normalizing it again must not change it (no
    double expansion of abbreviations, numbers or Roman numerals).

    Without a lexicon only: a lexicon term glued to a number (``0AI``) is not a whole word on
    the first pass, but becomes one once the number is spelled out (``không AI``), so a
    second pass would apply the lexicon. Accepted: such text is rare and the first pass is
    what gets synthesized.
    """
    once = normalize_for_tts(text, lexicon=EMPTY_LEXICON)
    assume(not DIGIT.search(once))
    assert normalize_for_tts(once, lexicon=EMPTY_LEXICON) == once


# ---- Segmenter ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Block:
    kind: str
    text: str


blocks_st = st.lists(
    st.builds(Block, kind=st.sampled_from(["heading", "paragraph", "paragraph"]), text=prose),
    max_size=8,
)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    blocks=blocks_st,
    max_chars=st.integers(min_value=1, max_value=120),
    intro=st.one_of(st.none(), prose),
    lex=lexicons,
)
def test_segmenter_invariants(
    blocks: list[Block], max_chars: int, intro: str | None, lex: Lexicon
) -> None:
    segs = build_segments(blocks, max_chars=max_chars, lexicon=lex, intro=intro)

    # idx contiguous; intro first; para_idx non-decreasing (order preserved).
    assert [s.idx for s in segs] == list(range(len(segs)))
    para = [s.para_idx for s in segs]
    assert para == sorted(para)
    assert all(s.kind == "intro" for s in segs if s.para_idx == -1)
    for s in segs:
        if s.para_idx >= 0:
            assert s.kind == ("heading" if blocks[s.para_idx].kind == "heading" else "body")

        # Hard bound: the TTS text always fits (overlong single tokens are hard-split).
        assert 0 < len(s.text_tts) <= max_chars
        assert any(c.isalnum() for c in s.text_tts)
        assert s.pause_after_ms >= 0
        # Display text maps to TTS text, except continuation pieces of a hard split.
        if s.text_display:
            norm = normalize_for_tts(
                s.text_display, lexicon=lex, heading=s.kind == "heading", language="vi"
            )
            assert norm == s.text_tts or len(norm) > max_chars

    # The display pieces of each block rebuild its display text: same letters and digits in
    # the same order (only whitespace and speechless punctuation such as "..." may be lost).
    for i, block in enumerate(blocks):
        joined = "".join(s.text_display for s in segs if s.para_idx == i)
        source = normalize_display(block.text)
        assert _alnum(joined) == _alnum(source), (block, [s.text_display for s in segs])


def _alnum(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


@settings(max_examples=150, deadline=None)
@given(
    words=st.lists(st.text(alphabet="abcdeghiklmnou", min_size=1, max_size=12), min_size=1),
    max_chars=st.integers(min_value=12, max_value=80),
)
def test_plain_paragraph_round_trips_exactly(words: list[str], max_chars: int) -> None:
    """Letters-only prose: nothing is dropped, so segments rebuild the paragraph exactly."""
    text = " ".join(words) + "."
    segs = build_segments([Block("paragraph", text)], max_chars=max_chars, lexicon=EMPTY_LEXICON)
    assert " ".join(s.text_display for s in segs) == text
    assert all(len(s.text_tts) <= max_chars for s in segs)


@settings(max_examples=100, deadline=None)
@given(blocks=blocks_st, max_chars=st.integers(min_value=1, max_value=120))
def test_segmenter_is_deterministic(blocks: list[Block], max_chars: int) -> None:
    a = build_segments(blocks, max_chars=max_chars, lexicon=EMPTY_LEXICON)
    b = build_segments(list(blocks), max_chars=max_chars, lexicon=EMPTY_LEXICON)
    assert a == b
