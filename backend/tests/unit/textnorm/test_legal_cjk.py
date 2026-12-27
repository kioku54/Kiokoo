"""Legal document numbers and Hán (CJK) characters in Vietnamese TTS text."""

from __future__ import annotations

import pytest
import structlog

from app.books.segments import build_book_segments
from app.core.config import Settings
from app.ingest import Block, ParsedChapter
from app.textnorm import Lexicon, build_segments, normalize_for_tts
from app.textnorm.cjk import has_cjk, strip_cjk, unglossed_cjk
from app.textnorm.legal import normalize_legal_numbers, spell_code

EMPTY = Lexicon()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Luật số 51/2001/QH10 sửa đổi.",
            "Luật số năm mươi mốt, năm hai nghìn không trăm linh một, quy hát mười sửa đổi.",
        ),
        (
            "Nghị định 15/2020/NĐ-CP quy định",
            "Nghị định số mười lăm, năm hai nghìn không trăm hai mươi, nờ đê xê pê quy định",
        ),
        (
            "Thông tư 01/2021/TT-BTC.",
            "Thông tư số một, năm hai nghìn không trăm hai mươi mốt, tê tê bê tê xê.",
        ),
        (
            "Pháp lệnh 29/2000/PL-UBTVQH10",
            "Pháp lệnh số hai mươi chín, năm hai nghìn, pê lờ u bê tê vê quy hát mười",
        ),
        (
            # No year; the code is not expanded as the abbreviation UBND, the later one is.
            "Quyết định 1234/QĐ-UBND của UBND tỉnh",
            "Quyết định số một nghìn hai trăm ba mươi tư, quy đê u bê nờ dê "
            "của ủy ban nhân dân tỉnh",
        ),
        (
            "Thông tư liên tịch 08/2013/TTLT-BTP-BNV",
            "Thông tư liên tịch số tám, năm hai nghìn không trăm mười ba, "
            "tê tê lờ tê bê tê pê bê nờ vê",
        ),
        ("Số 51/2001/QH10", "Số năm mươi mốt, năm hai nghìn không trăm linh một, quy hát mười"),
    ],
)
def test_legal_document_numbers(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Not legal numbers: dates, fractions, lower-case or one-letter codes stay as before.
        ("ngày 2/9/1945", "ngày hai tháng chín năm một nghìn chín trăm bốn mươi lăm"),
        ("tháng 9/1945", "tháng chín năm một nghìn chín trăm bốn mươi lăm"),
        ("tỉ lệ 3/40", "tỉ lệ ba trên bốn mươi"),
        ("60 km/h", "sáu mươi ki lô mét trên giờ"),
        ("lối 5/A", "lối năm/A"),
    ],
)
def test_other_slashes_are_not_legal_numbers(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


def test_spell_code() -> None:
    assert spell_code("QH10") == "quy hát mười"
    assert spell_code("NĐ-CP") == "nờ đê xê pê"
    assert spell_code("TT-BTC") == "tê tê bê tê xê"


def test_legal_pass_alone_and_lexicon_wins() -> None:
    assert normalize_legal_numbers("abc") == "abc"
    lexicon = Lexicon([("NĐ-CP", "Nghị định Chính phủ")])
    # The user's lexicon runs first: the code is then no longer an upper-case code.
    assert "Nghị định Chính phủ" in normalize_for_tts("15/2020/NĐ-CP", lexicon=lexicon)


# ---- Hán characters ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Chinh phụ ngâm (征婦吟) là khúc ngâm.", "Chinh phụ ngâm là khúc ngâm."),
        ("Chinh phụ ngâm（征婦吟）.", "Chinh phụ ngâm."),
        ("Hồng nhan (紅顏) đa truân, (薄命)", "Hồng nhan đa truân,"),
        ("征婦吟曲 Chinh phụ ngâm khúc", "Chinh phụ ngâm khúc"),
        ("Thiên địa phong trần 天地風塵", "Thiên địa phong trần"),
        ("chữ 人 là người", "chữ là người"),
        ("天地風塵。", ""),
        ("「人」", ""),
        ("ひらがな và カタカナ", "và"),
        ("𠀀 chữ Nôm", "chữ Nôm"),  # extension B (chữ Nôm)
    ],
)
def test_cjk_never_reaches_tts(text: str, expected: str) -> None:
    out = normalize_for_tts(text, lexicon=EMPTY)
    assert out == expected
    assert not has_cjk(out)


def test_cjk_kept_for_non_vietnamese_books() -> None:
    assert normalize_for_tts("天地 (heaven)", lexicon=EMPTY, language="zh") == "天地 (heaven)"


def test_unglossed_cjk_counts_only_text_outside_glosses() -> None:
    assert unglossed_cjk("Chinh phụ ngâm (征婦吟)") == 0
    assert unglossed_cjk("征婦吟 Chinh phụ ngâm") == 3
    assert unglossed_cjk("không có") == 0
    assert strip_cjk("không có") == "không có"


def test_display_keeps_cjk_and_hán_only_lines_are_not_segments() -> None:
    blocks = [
        Block("paragraph", "Chinh phụ ngâm (征婦吟) là khúc ngâm."),
        Block("paragraph", "天地風塵，紅顏多屯。"),
        Block("paragraph", "Thuở trời đất nổi cơn gió bụi."),
    ]
    segments = build_segments(blocks, max_chars=200, lexicon=EMPTY)
    assert [(s.para_idx, s.text_display, s.text_tts) for s in segments] == [
        (0, "Chinh phụ ngâm (征婦吟) là khúc ngâm.", "Chinh phụ ngâm là khúc ngâm."),
        (2, "Thuở trời đất nổi cơn gió bụi.", "Thuở trời đất nổi cơn gió bụi."),
    ]


def test_unglossed_cjk_is_logged_once_per_chapter() -> None:
    chapter = ParsedChapter(
        idx=0,
        title="Chương 1",
        group_title=None,
        source_href="c1.xhtml",
        blocks=(
            Block("paragraph", "Chinh phụ ngâm (征婦吟)."),
            Block("paragraph", "天地風塵"),
            Block("paragraph", "紅顏多屯 Hồng nhan"),
        ),
    )
    with structlog.testing.capture_logs() as logs:
        build_book_segments(
            [chapter], settings=Settings(), lexicon=EMPTY, intro="Sách", language="vi"
        )
    warnings = [e for e in logs if e["event"] == "textnorm.cjk_dropped"]
    assert len(warnings) == 1
    assert warnings[0]["blocks"] == 2 and warnings[0]["chars"] == 8
