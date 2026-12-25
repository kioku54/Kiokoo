"""Table-driven normalization cases: input -> expected TTS text (Vietnamese)."""

from __future__ import annotations

import pytest

from app.textnorm import Lexicon, normalize_display, normalize_for_tts
from app.textnorm.abbreviations import expand_abbreviations
from app.textnorm.dates import normalize_dates_times
from app.textnorm.footnotes import remove_footnote_markers
from app.textnorm.numbers import read_integer
from app.textnorm.roman import normalize_roman, roman_to_int
from app.textnorm.unicode import normalize_unicode

EMPTY = Lexicon()

# --- read_integer: (value, expected) --------------------------------------------------------
INTEGER_CASES: list[tuple[int, str]] = [
    (0, "không"),
    (1, "một"),
    (4, "bốn"),
    (5, "năm"),
    (10, "mười"),
    (11, "mười một"),
    (14, "mười bốn"),
    (15, "mười lăm"),
    (19, "mười chín"),
    (20, "hai mươi"),
    (21, "hai mươi mốt"),
    (24, "hai mươi tư"),
    (25, "hai mươi lăm"),
    (31, "ba mươi mốt"),
    (44, "bốn mươi tư"),
    (55, "năm mươi lăm"),
    (99, "chín mươi chín"),
    (100, "một trăm"),
    (101, "một trăm linh một"),
    (104, "một trăm linh bốn"),
    (105, "một trăm linh năm"),
    (110, "một trăm mười"),
    (111, "một trăm mười một"),
    (115, "một trăm mười lăm"),
    (121, "một trăm hai mươi mốt"),
    (999, "chín trăm chín mươi chín"),
    (1000, "một nghìn"),
    (1001, "một nghìn không trăm linh một"),
    (1005, "một nghìn không trăm linh năm"),
    (1010, "một nghìn không trăm mười"),
    (1015, "một nghìn không trăm mười lăm"),
    (1100, "một nghìn một trăm"),
    (1945, "một nghìn chín trăm bốn mươi lăm"),
    (2000, "hai nghìn"),
    (2024, "hai nghìn không trăm hai mươi tư"),
    (10_000, "mười nghìn"),
    (21_000, "hai mươi mốt nghìn"),
    (105_000, "một trăm linh năm nghìn"),
    (1_000_000, "một triệu"),
    (1_000_005, "một triệu không trăm linh năm"),
    (2_000_000, "hai triệu"),
    (2_005_000, "hai triệu không trăm linh năm nghìn"),
    (1_500_000, "một triệu năm trăm nghìn"),
    (1_000_000_000, "một tỷ"),
    (1_000_500_000, "một tỷ năm trăm nghìn"),
    (1_000_000_000_000, "một nghìn tỷ"),
    (-7, "âm bảy"),
]


@pytest.mark.parametrize(("value", "expected"), INTEGER_CASES)
def test_read_integer(value: int, expected: str) -> None:
    assert read_integer(value) == expected


# --- full pipeline: (input, expected) -------------------------------------------------------
NUMBER_CASES: list[tuple[str, str]] = [
    ("1.000", "một nghìn"),
    ("1.005", "một nghìn không trăm linh năm"),
    ("2.000.000", "hai triệu"),
    ("1.000.000.000", "một tỷ"),
    ("Có 12 người", "Có mười hai người"),
    ("3,14", "ba phẩy mười bốn"),
    ("0,05", "không phẩy không năm"),
    ("0,5", "không phẩy năm"),
    ("12,5", "mười hai phẩy năm"),
    ("2,50", "hai phẩy năm mươi"),
    ("1.234,56", "một nghìn hai trăm ba mươi tư phẩy năm mươi sáu"),
    ("3,14159", "ba phẩy một bốn một năm chín"),
    ("1,000,000", "một triệu"),
    ("3.5", "ba chấm năm"),
    ("phiên bản 1.2.3", "phiên bản một chấm hai chấm ba"),
    ("-5", "âm năm"),
    ("Nhiệt độ -5 độ", "Nhiệt độ âm năm độ"),
    ("(-3)", "(âm ba)"),
    ("từ 3-5 người", "từ ba đến năm người"),
    ("từ 3 - 5 người", "từ ba đến năm người"),
    ("năm 1945–1975", "năm một nghìn chín trăm bốn mươi lăm đến một nghìn chín trăm bảy mươi lăm"),
    ("trang 10–12", "trang mười đến mười hai"),
    ("COVID-19", "COVID mười chín"),
    ("H5N1", "H năm N một"),
    ("007", "không không bảy"),
    ("số 0912", "số không chín một hai"),
    ("thứ 2", "thứ hai"),
    ("Thứ 4", "Thứ tư"),
    ("thứ 1", "thứ nhất"),
    ("lần thứ 5", "lần thứ năm"),
    ("hạng 1", "hạng nhất"),
    ("hạng 2", "hạng nhì"),
    ("giải 4", "giải tư"),
    ("lớp 1", "lớp một"),
    ("10/15 điểm", "mười trên mười lăm điểm"),
    ("50/50", "năm mươi trên năm mươi"),
    ("tỷ số 2:1", "tỷ số hai một"),
    (
        "Ông sinh năm 1945, mất năm 2024.",
        "Ông sinh năm một nghìn chín trăm bốn mươi lăm, mất năm hai nghìn không trăm hai mươi tư.",
    ),
    ("thập niên 90", "thập niên chín mươi"),
    ("21 tuổi", "hai mươi mốt tuổi"),
    ("có 24 giờ", "có hai mươi tư giờ"),
    ("1.000.000.000.000", "một nghìn tỷ"),
]

PERCENT_CURRENCY_CASES: list[tuple[str, str]] = [
    ("50%", "năm mươi phần trăm"),
    ("12,5%", "mười hai phẩy năm phần trăm"),
    ("tăng 5 %", "tăng năm phần trăm"),
    ("10-20%", "mười đến hai mươi phần trăm"),
    ("100.000đ", "một trăm nghìn đồng"),
    ("100.000 đ", "một trăm nghìn đồng"),
    ("100.000 VNĐ", "một trăm nghìn đồng"),
    ("100.000VND", "một trăm nghìn đồng"),
    ("5 triệu đ", "năm triệu đồng"),
    ("50 USD", "năm mươi đô la Mỹ"),
    ("USD 50", "năm mươi đô la Mỹ"),
    ("$5", "năm đô la"),
    ("5$", "năm đô la"),
    ("$1.000", "một nghìn đô la"),
    ("$5 triệu", "năm triệu đô la"),
    ("€20", "hai mươi ơ rô"),
    ("20 EUR", "hai mươi ơ rô"),
    ("£3", "ba bảng Anh"),
    ("5 điểm", "năm điểm"),
]

DATE_TIME_CASES: list[tuple[str, str]] = [
    ("15/8/2024", "ngày mười lăm tháng tám năm hai nghìn không trăm hai mươi tư"),
    ("15-8-2024", "ngày mười lăm tháng tám năm hai nghìn không trăm hai mươi tư"),
    ("15.08.2024", "ngày mười lăm tháng tám năm hai nghìn không trăm hai mươi tư"),
    ("ngày 2/9/1945", "ngày hai tháng chín năm một nghìn chín trăm bốn mươi lăm"),
    ("Ngày 30/4/1975", "Ngày ba mươi tháng tư năm một nghìn chín trăm bảy mươi lăm"),
    ("2024-08-15", "ngày mười lăm tháng tám năm hai nghìn không trăm hai mươi tư"),
    ("Ngày 2/9", "Ngày hai tháng chín"),
    ("Quốc khánh 2/9", "Quốc khánh ngày hai tháng chín"),
    ("sáng 2/9", "sáng ngày hai tháng chín"),
    ("hôm 1/5", "hôm một tháng năm"),
    ("mùng 4/4", "mùng bốn tháng tư"),
    ("tháng 9/1945", "tháng chín năm một nghìn chín trăm bốn mươi lăm"),
    ("9/1945", "tháng chín năm một nghìn chín trăm bốn mươi lăm"),
    ("tháng 4", "tháng tư"),
    ("Tháng 12", "Tháng mười hai"),
    ("tháng 1 năm 2000", "tháng một năm hai nghìn"),
    ("32/13", "ba mươi hai trên mười ba"),
    ("14h30", "mười bốn giờ ba mươi phút"),
    ("7h", "bảy giờ"),
    ("7h05", "bảy giờ năm phút"),
    ("7h00", "bảy giờ"),
    ("14:30", "mười bốn giờ ba mươi phút"),
    ("14:30:15", "mười bốn giờ ba mươi phút mười lăm giây"),
    ("lúc 0:15", "lúc không giờ mười lăm phút"),
    ("lúc 6h sáng", "lúc sáu giờ sáng"),
    ("từ 8h đến 17h", "từ tám giờ đến mười bảy giờ"),
    ("năm 2024", "năm hai nghìn không trăm hai mươi tư"),
]

ROMAN_CASES: list[tuple[str, str]] = [
    ("Chương IV", "Chương bốn"),
    ("Chương I", "Chương một"),
    ("CHƯƠNG XII: Trở về", "CHƯƠNG mười hai: Trở về"),
    ("Phần II", "Phần hai"),
    ("Quyển III", "Quyển ba"),
    ("Tập IX", "Tập chín"),
    ("Hồi XL", "Hồi bốn mươi"),
    ("thế kỷ XX", "thế kỷ hai mươi"),
    ("Thế kỷ XXI", "Thế kỷ hai mươi mốt"),
    ("thế kỉ XIV", "thế kỉ mười bốn"),
    ("Đại hội XIII", "Đại hội mười ba"),
    ("Chiến tranh thế giới thứ II", "Chiến tranh thế giới thứ hai"),
    ("lần thứ IV", "lần thứ tư"),
    ("I love you", "I love you"),
    ("Phần C", "Phần C"),
    ("Chương IIII", "Chương IIII"),
    ("Vua Louis XIV", "Vua Louis XIV"),
]

HEADING_CASES: list[tuple[str, str]] = [
    ("IV. Kết luận", "bốn. Kết luận"),
    ("XII", "mười hai"),
    ("I", "một"),
    ("III: Hành trình", "ba: Hành trình"),
    ("C. Phụ lục", "C. Phụ lục"),
    ("Chương 1", "Chương một"),
    ("Chương 3: Ngày 2/9", "Chương ba: Ngày hai tháng chín"),
    ("Isaac", "Isaac"),
]

ABBREVIATION_CASES: list[tuple[str, str]] = [
    ("TP.HCM", "thành phố Hồ Chí Minh"),
    ("TP. HCM đẹp", "thành phố Hồ Chí Minh đẹp"),
    ("Tp.HCM", "thành phố Hồ Chí Minh"),
    ("TPHCM", "thành phố Hồ Chí Minh"),
    ("TP. Đà Nẵng", "thành phố Đà Nẵng"),
    ("táo, lê, v.v.", "táo, lê, vân vân."),
    ("táo, lê, v.v... và cam", "táo, lê, vân vân và cam"),
    ("PGS.TS. Nguyễn Văn An", "phó giáo sư tiến sĩ Nguyễn Văn An"),
    ("GS. Lê", "giáo sư Lê"),
    ("TS. Hoa", "tiến sĩ Hoa"),
    ("ThS. Trần", "thạc sĩ Trần"),
    ("BS. Minh", "bác sĩ Minh"),
    ("UBND xã", "ủy ban nhân dân xã"),
    ("HĐND tỉnh", "hội đồng nhân dân tỉnh"),
    ("THPT Chu Văn An", "trung học phổ thông Chu Văn An"),
    ("THCS", "trung học cơ sở"),
    ("ĐHQG Hà Nội", "đại học quốc gia Hà Nội"),
    ("CLB bóng đá", "câu lạc bộ bóng đá"),
    ("NXB Kim Đồng", "nhà xuất bản Kim Đồng"),
    ("Công ty TNHH", "Công ty trách nhiệm hữu hạn"),
    ("năm 200 TCN", "năm hai trăm trước Công nguyên"),
    ("Q.1", "quận một"),
    ("P.5, Q.3", "phường năm, quận ba"),
    ("Q. 10", "quận mười"),
    ("tr. 25", "trang hai mươi lăm"),
    ("QL1A", "quốc lộ một A"),
    ("A & B", "A và B"),
    ("UBNDX", "UBNDX"),
    ("Q. Anh", "Q. Anh"),
]

UNIT_CASES: list[tuple[str, str]] = [
    ("5km", "năm ki lô mét"),
    ("5 km", "năm ki lô mét"),
    ("50m²", "năm mươi mét vuông"),
    ("50 m2", "năm mươi mét vuông"),
    ("3 m³", "ba mét khối"),
    ("60 km/h", "sáu mươi ki lô mét trên giờ"),
    ("30°C", "ba mươi độ C"),
    ("100g", "một trăm gam"),
    ("2 kg", "hai ki lô gam"),
    ("5 ha", "năm héc ta"),
    ("1,5m", "một phẩy năm mét"),
    ("10 cm", "mười xen ti mét"),
    ("500 ml", "năm trăm mi li lít"),
    ("16 GB", "mười sáu gi ga bai"),
    ("tôi và m", "tôi và m"),
]

FOOTNOTE_UNICODE_CASES: list[tuple[str, str]] = [
    ("Câu [1] này.", "Câu này."),
    ("Câu[12], tiếp.", "Câu, tiếp."),
    ("Câu (*) này.", "Câu này."),
    ("Câu [*] này.", "Câu này."),
    ("Câu¹² này.", "Câu này."),
    ("Hà Nội* là thủ đô.", "Hà Nội là thủ đô."),
    ("Tên† ở đây", "Tên ở đây"),
    ("Danh sách (1) giữ nguyên", "Danh sách (một) giữ nguyên"),
    ("“Xin chào” — anh nói…", '"Xin chào" – anh nói...'),
    ("‘Ừ’", "'Ừ'"),
    ("a\u00a0b\tc\n d", "a b c d"),
    ("zero\u200bwidth", "zerowidth"),
    ("so\u00adft", "soft"),
    ("Ho\u0300a", "Hòa"),
    ("Đợi . . . đã", "Đợi ... đã"),
    ("Thế.....", "Thế..."),
    ("  khoảng   trắng  ", "khoảng trắng"),
]

MIXED_CASES: list[tuple[str, str]] = [
    (
        "Ngày 2/9/1945, tại Quảng trường Ba Đình, Hà Nội.",
        (
            "Ngày hai tháng chín năm một nghìn chín trăm bốn mươi lăm, "
            "tại Quảng trường Ba Đình, Hà Nội."
        ),
    ),
    (
        "Giá vàng tăng 2,5% lên 85 triệu đồng.",
        "Giá vàng tăng hai phẩy năm phần trăm lên tám mươi lăm triệu đồng.",
    ),
    (
        "Lúc 7h30 sáng 15/3, đoàn xuất phát.",
        "Lúc bảy giờ ba mươi phút sáng ngày mười lăm tháng ba, đoàn xuất phát.",
    ),
    ("Ông ấy 105 tuổi.", "Ông ấy một trăm linh năm tuổi."),
    ("Đội về thứ 3 với 21 điểm.", "Đội về thứ ba với hai mươi mốt điểm."),
    (
        "Dân số TP.HCM khoảng 9 triệu người.",
        "Dân số thành phố Hồ Chí Minh khoảng chín triệu người.",
    ),
    ("Chương IV kể về thế kỷ XIX.", "Chương bốn kể về thế kỷ mười chín."),
    ("Anh chạy 42,195 km.", "Anh chạy bốn mươi hai phẩy một trăm chín mươi lăm ki lô mét."),
    ("Năm 1975, ông 20 tuổi.", "Năm một nghìn chín trăm bảy mươi lăm, ông hai mươi tuổi."),
    ("Có 3 người.", "Có ba người."),
    ("Không có số.", "Không có số."),
    ("Diện tích 1.000m².", "Diện tích một nghìn mét vuông."),
    ("Giá 1.500.000 VNĐ/tháng", "Giá một triệu năm trăm nghìn đồng/tháng"),
]

ALL_PIPELINE_CASES = (
    NUMBER_CASES
    + PERCENT_CURRENCY_CASES
    + DATE_TIME_CASES
    + ROMAN_CASES
    + ABBREVIATION_CASES
    + UNIT_CASES
    + FOOTNOTE_UNICODE_CASES
    + MIXED_CASES
)


@pytest.mark.parametrize(("text", "expected"), ALL_PIPELINE_CASES)
def test_normalize_for_tts(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


@pytest.mark.parametrize(("text", "expected"), HEADING_CASES)
def test_normalize_heading(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY, heading=True) == expected


def test_case_count_meets_target() -> None:
    total = len(INTEGER_CASES) + len(ALL_PIPELINE_CASES) + len(HEADING_CASES)
    assert total >= 150


# --- module-level checks ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("numeral", "value"),
    [("I", 1), ("IV", 4), ("IX", 9), ("XIV", 14), ("XL", 40), ("XC", 90), ("MCMXLV", 1945)],
)
def test_roman_to_int(numeral: str, value: int) -> None:
    assert roman_to_int(numeral) == value


@pytest.mark.parametrize("numeral", ["", "IIII", "VV", "IC", "iv", "ABC"])
def test_roman_to_int_rejects_invalid(numeral: str) -> None:
    assert roman_to_int(numeral) is None


def test_roman_only_at_heading_start_when_heading() -> None:
    assert normalize_roman("IV. Kết luận") == "IV. Kết luận"
    assert normalize_roman("IV. Kết luận", heading=True) == "bốn. Kết luận"


def test_dates_module_leaves_invalid_dates() -> None:
    assert normalize_dates_times("31/02 và 40/5") == "ngày ba mươi mốt tháng hai và 40/5"
    assert normalize_dates_times("25:00") == "25:00"


def test_abbreviation_module_units_need_a_number() -> None:
    assert expand_abbreviations("m và km") == "m và km"
    assert expand_abbreviations("5km") == "5 ki lô mét"


def test_footnotes_keep_area_units() -> None:
    assert remove_footnote_markers("20m² và 3cm³") == "20m² và 3cm³"
    assert remove_footnote_markers("chú thích²") == "chú thích"


def test_unicode_is_idempotent() -> None:
    text = "“Xin chào” — anh nói… \u00a0\u200b"
    once = normalize_unicode(text)
    assert normalize_unicode(once) == once


def test_display_keeps_wording() -> None:
    assert normalize_display("Ngày 2/9 [1], TP.HCM…") == "Ngày 2/9, TP.HCM..."


def test_tts_is_idempotent_on_display_text() -> None:
    display = normalize_display("Chương IV: ngày 2/9/1945 [3]")
    assert normalize_for_tts(display, lexicon=EMPTY, heading=True) == normalize_for_tts(
        "Chương IV: ngày 2/9/1945 [3]", lexicon=EMPTY, heading=True
    )


def test_non_vietnamese_language_skips_vietnamese_passes() -> None:
    lexicon = Lexicon([("Hermione", "Her-my-oh-nee")])
    assert (
        normalize_for_tts("Hermione was 12 [1].", lexicon=lexicon, language="en")
        == "Her-my-oh-nee was 12."
    )


def test_language_variants_are_vietnamese() -> None:
    assert normalize_for_tts("5", lexicon=EMPTY, language="vi-VN") == "năm"
    assert normalize_for_tts("5", lexicon=EMPTY, language="VI") == "năm"


# --- regressions found on the real-world corpus (tests/corpus) -------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Section numbers set as plain paragraphs (Wikisource: Tắt đèn, Cung oán ngâm khúc).
        ("VIII", "tám"),
        ("I", "một"),
        ("- III -", "- ba -"),
        ("II. -", "hai. -"),
        ("XX.", "hai mươi."),
        # "Việt Nam phong tục": section titles set as body paragraphs.
        ("IV.– PHỤNG-SỰ TỔ-TÔN", "bốn.– PHỤNG-SỰ TỔ-TÔN"),
        ("XLVI.- CUỘC TIÊU KHIỂN", "bốn mươi sáu.- CUỘC TIÊU KHIỂN"),
        # Not numerals on their own: initials, labels, invalid numerals.
        ("V. T. P.", "V. T. P."),
        ("Mục C", "Mục C"),
        ("C", "C"),
        ("IIII", "IIII"),
    ],
)
def test_standalone_roman_numeral_paragraph(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Vũ Trọng Phụng, "Làm đĩ" (1939): "Ngày 21-2-39".
        ("Ngày 21-2-39", "Ngày hai mươi mốt tháng hai năm ba mươi chín"),
        ("12/5/98", "ngày mười hai tháng năm năm chín mươi tám"),
        ("1.2.10", "một chấm hai chấm mười"),  # dotted: a version/section number, not a date
        ("40-2-39", "bốn mươi đến hai đến ba mươi chín"),  # not a date: unchanged rules
    ],
)
def test_dates_with_two_digit_year(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # "Hoàng Lê nhất thống chí": "… tham-quân v.v... Thế là …" in one segment.
        ("tham-quân v.v... Thế là", "tham-quân vân vân. Thế là"),
        ("thư từ, v.v. Sau đó", "thư từ, vân vân. Sau đó"),
        ('v.v. "Anh nói"', 'vân vân. "Anh nói"'),
        ("điện bảng v.v... đều đã", "điện bảng vân vân đều đã"),
        ("thư từ, v.v.", "thư từ, vân vân."),
    ],
)
def test_etc_before_a_new_sentence_keeps_the_full_stop(text: str, expected: str) -> None:
    assert normalize_for_tts(text, lexicon=EMPTY) == expected


def test_latin_eth_is_read_as_vietnamese_d() -> None:
    # Chinh phụ ngâm / Nửa chừng xuân on Wikisource: "Ðông" written with U+00D0.
    assert normalize_for_tts("Ðông phong, Ðó là ÐH", lexicon=EMPTY) == ("Đông phong, Đó là đại học")
    assert normalize_display("Ðông") == "Ðông"  # the display text keeps the book's characters
    assert normalize_for_tts("Ðóra", lexicon=EMPTY, language="is") == "Ðóra"


def test_spaced_footnote_markers_removed() -> None:
    # "Lều chõng": "… trước tết Hạ chí năm ngày ( * )".
    assert normalize_display("trước tết Hạ chí năm ngày ( * )") == "trước tết Hạ chí năm ngày"
    assert normalize_display("câu [ 2 ], tiếp") == "câu, tiếp"
    assert normalize_display("(1) mục") == "(1) mục"  # list numbers are kept


def test_bidi_marks_removed() -> None:
    # Wikisource navigation text: "· \u200eKhiếu nại".
    assert normalize_unicode("thủy văn · \u200eKhiếu nại\u200f \u2066x\u2069") == (
        "thủy văn · Khiếu nại x"
    )
