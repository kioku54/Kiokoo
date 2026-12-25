from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest

from app.textnorm import (
    INTRO_PARA_IDX,
    Lexicon,
    PauseConfig,
    SegmentDraft,
    build_segments,
    normalize_for_tts,
)

EMPTY = Lexicon()


@dataclass(frozen=True)
class Block:
    kind: str
    text: str


def H(text: str) -> Block:
    return Block("heading", text)


def P(text: str) -> Block:
    return Block("paragraph", text)


LONG_NO_PUNCT = " ".join(["một con mèo nhỏ chạy qua sân nhà"] * 12)  # ~400 chars, no punctuation

CHAPTER = [
    H("Chương IV. Trở về"),
    P("Ngày 2/9/1945, trời trong xanh. Mọi người đổ ra đường. Ai cũng vui."),
    P(""),
    P(
        'Anh ấy nói: "Đi thôi!" Rồi cả hai cùng đi, chậm rãi, qua những con phố dài; '
        "gió thổi nhẹ, lá rơi lả tả – một buổi chiều thật đẹp ở TP.HCM."
    ),
    P("* * *"),
    P(LONG_NO_PUNCT),
]


def _segments(max_chars: int = 80, intro: str | None = None) -> list[SegmentDraft]:
    return build_segments(CHAPTER, max_chars=max_chars, lexicon=EMPTY, intro=intro)


@pytest.mark.parametrize("max_chars", [20, 40, 80, 120, 200, 1000])
def test_max_chars_respected(max_chars: int) -> None:
    for seg in _segments(max_chars):
        assert 0 < len(seg.text_tts) <= max_chars


@pytest.mark.parametrize("max_chars", [20, 80, 200])
def test_tts_matches_display_and_hash(max_chars: int) -> None:
    overflow = ""  # TTS of a single over-long token that had to be hard-split
    for seg in _segments(max_chars):
        heading = seg.kind == "heading"
        assert seg.text_hash == hashlib.sha256(seg.text_tts.encode()).hexdigest()
        if seg.text_display:
            expected = normalize_for_tts(seg.text_display, lexicon=EMPTY, heading=heading)
            if len(expected) <= max_chars:
                assert seg.text_tts == expected
                continue
            overflow = expected
        assert seg.text_tts in overflow


def test_idx_contiguous_and_kinds() -> None:
    segs = _segments(80, intro="Dế Mèn phiêu lưu ký, Tô Hoài")
    assert [s.idx for s in segs] == list(range(len(segs)))
    assert segs[0].kind == "intro"
    assert segs[0].para_idx == INTRO_PARA_IDX
    assert segs[0].pause_after_ms == 1000
    assert segs[1].kind == "heading"
    assert segs[1].text_tts == "Chương bốn. Trở về"
    assert {s.kind for s in segs[2:]} == {"body"}


def test_para_idx_maps_to_block_index_and_skips_empty() -> None:
    segs = _segments(80)
    para = sorted({s.para_idx for s in segs})
    assert para == [0, 1, 3, 5]  # block 2 is empty, block 4 is a scene break without speech


def test_paragraph_boundaries_never_crossed() -> None:
    segs = _segments(1000)
    by_para: dict[int, list[SegmentDraft]] = {}
    for seg in segs:
        by_para.setdefault(seg.para_idx, []).append(seg)
    # With a huge max_chars every paragraph is exactly one segment.
    assert all(len(v) == 1 for v in by_para.values())
    assert by_para[1][0].text_display == (
        "Ngày 2/9/1945, trời trong xanh. Mọi người đổ ra đường. Ai cũng vui."
    )


def test_short_sentences_merged_within_paragraph() -> None:
    segs = build_segments([P("Một. Hai. Ba."), P("Bốn.")], max_chars=100, lexicon=EMPTY)
    assert [s.text_display for s in segs] == ["Một. Hai. Ba.", "Bốn."]


def test_merge_stops_at_max_chars() -> None:
    segs = build_segments([P("Câu số một. Câu số hai. Câu số ba.")], max_chars=24, lexicon=EMPTY)
    assert [s.text_display for s in segs] == ["Câu số một. Câu số hai.", "Câu số ba."]


def test_pauses() -> None:
    pauses = PauseConfig(heading_ms=801, paragraph_end_ms=601, sentence_ms=251, intro_ms=1001)
    segs = build_segments(
        [H("Chương 1"), P("Câu một. Câu hai."), P("Câu ba.")],
        max_chars=10,
        lexicon=EMPTY,
        intro="Giới thiệu",
        pauses=pauses,
    )
    got = [(s.kind, s.text_display, s.pause_after_ms) for s in segs]
    assert got == [
        ("intro", "Giới thiệu", 1001),
        ("heading", "Chương 1", 801),
        ("body", "Câu một.", 251),
        ("body", "Câu hai.", 601),
        ("body", "Câu ba.", 601),
    ]


def test_default_pauses() -> None:
    assert PauseConfig() == PauseConfig(
        heading_ms=800, paragraph_end_ms=600, sentence_ms=250, intro_ms=1000, scene_break_ms=1200
    )


@pytest.mark.parametrize("scene_break", ["* * *", "***", "—", "–", "~", "* [1] *", "…"])
def test_scene_break_extends_previous_pause(scene_break: str) -> None:
    segs = build_segments(
        [P("Trước đó."), P(scene_break), P("Sau đó.")], max_chars=100, lexicon=EMPTY
    )
    assert [(s.text_display, s.pause_after_ms, s.para_idx) for s in segs] == [
        ("Trước đó.", 1200, 0),
        ("Sau đó.", 600, 2),
    ]


def test_scene_break_uses_config_and_does_not_accumulate() -> None:
    pauses = PauseConfig(scene_break_ms=2000)
    segs = build_segments(
        [P("Một."), P("***"), P("* * *"), P("Hai.")], max_chars=100, lexicon=EMPTY, pauses=pauses
    )
    assert [s.pause_after_ms for s in segs] == [2000, 600]


def test_scene_break_never_shortens_a_longer_pause() -> None:
    pauses = PauseConfig(heading_ms=1500, scene_break_ms=1200)
    segs = build_segments(
        [H("Chương 1"), P("***"), P("Một.")], max_chars=50, lexicon=EMPTY, pauses=pauses
    )
    assert [s.pause_after_ms for s in segs] == [1500, 600]


def test_scene_break_at_chapter_start_is_ignored() -> None:
    segs = build_segments([P("* * *"), P("Một.")], max_chars=50, lexicon=EMPTY)
    assert [(s.idx, s.text_display, s.pause_after_ms) for s in segs] == [(0, "Một.", 600)]


def test_scene_break_after_intro() -> None:
    segs = build_segments([P("~"), P("Một.")], max_chars=50, lexicon=EMPTY, intro="Tựa")
    assert [(s.kind, s.pause_after_ms) for s in segs] == [("intro", 1200), ("body", 600)]


def test_long_sentence_split_at_clause_punctuation_first() -> None:
    text = "Trời mưa to, gió thổi mạnh; cây đổ: đường ngập – xe kẹt."
    segs = build_segments([P(text)], max_chars=20, lexicon=EMPTY)
    assert [s.text_display for s in segs] == [
        "Trời mưa to,",
        "gió thổi mạnh;",
        "cây đổ: đường ngập –",
        "xe kẹt.",
    ]
    assert " ".join(s.text_display for s in segs) == text


def test_long_sentence_without_punctuation_split_at_spaces() -> None:
    segs = build_segments([P(LONG_NO_PUNCT)], max_chars=50, lexicon=EMPTY)
    assert len(segs) > 1
    assert all(len(s.text_tts) <= 50 for s in segs)
    assert " ".join(s.text_display for s in segs) == LONG_NO_PUNCT
    assert [s.pause_after_ms for s in segs] == [250] * (len(segs) - 1) + [600]


def test_overlong_single_token_is_hard_split() -> None:
    token = "x" * 45
    segs = build_segments([P(f"Link {token} hết.")], max_chars=20, lexicon=EMPTY)
    assert all(0 < len(s.text_tts) <= 20 for s in segs)
    assert "".join(s.text_tts for s in segs).count("x") == 45
    displays = [s.text_display for s in segs]
    assert displays.count(token) == 1
    assert "" in displays  # continuation pieces carry no display text


@pytest.mark.parametrize("token", ["!" * 25 + "abc", "(" * 20 + "x" * 30, ":0"])
def test_hard_split_token_keeps_its_display_text_when_first_piece_is_speechless(
    token: str,
) -> None:
    """Regression: the hard split's first piece carried the display text but was then
    dropped for having no letter/digit, so the token vanished from the readable text."""
    max_chars = 1 if token == ":0" else 20
    segs = build_segments([P(token)], max_chars=max_chars, lexicon=EMPTY)
    assert segs
    assert [s.text_display for s in segs].count(token) == 1
    assert segs[0].text_display == token
    assert all(s.text_display == "" for s in segs[1:])


def test_heading_split_when_too_long() -> None:
    heading = "Chương XII: Những ngày dài, những đêm thâu, và những giấc mơ"
    segs = build_segments([H(heading)], max_chars=25, lexicon=EMPTY)
    assert len(segs) > 1
    assert {s.kind for s in segs} == {"heading"}
    assert segs[-1].pause_after_ms == 800
    assert all(s.pause_after_ms == 250 for s in segs[:-1])
    assert segs[0].text_tts.startswith("Chương mười hai")


def test_heading_not_sentence_split() -> None:
    segs = build_segments([H("Phần I. Mở đầu. Bối cảnh")], max_chars=200, lexicon=EMPTY)
    assert len(segs) == 1
    assert segs[0].text_tts == "Phần một. Mở đầu. Bối cảnh"


def test_lexicon_applied_and_length_measured_on_tts() -> None:
    lex = Lexicon([("WHO", "Tổ chức Y tế Thế giới")])
    segs = build_segments([P("WHO họp. WHO nói.")], max_chars=30, lexicon=lex)
    assert [s.text_tts for s in segs] == [
        "Tổ chức Y tế Thế giới họp.",
        "Tổ chức Y tế Thế giới nói.",
    ]
    assert [s.text_display for s in segs] == ["WHO họp.", "WHO nói."]


def test_intro_skipped_when_blank() -> None:
    segs = build_segments([P("Câu.")], max_chars=50, lexicon=EMPTY, intro="   ")
    assert [s.kind for s in segs] == ["body"]


def test_empty_input() -> None:
    assert build_segments([], max_chars=50, lexicon=EMPTY) == []
    assert build_segments([P(""), H("  ")], max_chars=50, lexicon=EMPTY) == []


def test_invalid_max_chars() -> None:
    with pytest.raises(ValueError):
        build_segments([P("x")], max_chars=0, lexicon=EMPTY)


def test_deterministic() -> None:
    first = _segments(60, intro="Tựa sách, Tác giả")
    for _ in range(3):
        assert _segments(60, intro="Tựa sách, Tác giả") == first


def test_footnotes_removed_from_display() -> None:
    segs = build_segments([P("Câu có chú thích[1]. Câu khác.")], max_chars=200, lexicon=EMPTY)
    assert segs[0].text_display == "Câu có chú thích. Câu khác."


def test_non_vietnamese_language() -> None:
    segs = build_segments([P("It has 3 cats.")], max_chars=200, lexicon=EMPTY, language="en")
    assert segs[0].text_tts == "It has 3 cats."
