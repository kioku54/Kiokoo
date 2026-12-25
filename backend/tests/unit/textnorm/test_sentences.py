from __future__ import annotations

import pytest

from app.textnorm.sentences import split_sentences

CASES: list[tuple[str, list[str]]] = [
    ("", []),
    ("   ", []),
    ("Một câu.", ["Một câu."]),
    ("Câu một. Câu hai! Câu ba?", ["Câu một.", "Câu hai!", "Câu ba?"]),
    (
        "Ông sinh năm 1945. 20 năm sau ông mất.",
        ["Ông sinh năm 1945.", "20 năm sau ông mất."],
    ),
    (
        "Giá là 3.5 triệu, tức 1.000.000 đồng. Rẻ quá.",
        ["Giá là 3.5 triệu, tức 1.000.000 đồng.", "Rẻ quá."],
    ),
    ("Nhiệt độ 12,5 độ. Trời lạnh.", ["Nhiệt độ 12,5 độ.", "Trời lạnh."]),
    (
        "PGS.TS. Nguyễn Văn A đến TP. Hồ Chí Minh. Ông ở đó.",
        ["PGS.TS. Nguyễn Văn A đến TP. Hồ Chí Minh.", "Ông ở đó."],
    ),
    ("GS. Lê và ThS. Trần đến.", ["GS. Lê và ThS. Trần đến."]),
    ("Nhà ở Q. Ba Đình. Rất đẹp.", ["Nhà ở Q. Ba Đình.", "Rất đẹp."]),
    ("Nguyễn A. Bình đến.", ["Nguyễn A. Bình đến."]),
    ("Ồ... thế à? Vâng.", ["Ồ... thế à?", "Vâng."]),
    ("Chờ đã... Anh đi đâu?", ["Chờ đã...", "Anh đi đâu?"]),
    ('"Đi đi!" anh nói.', ['"Đi đi!" anh nói.']),
    (
        'Anh ấy nói: "Đi thôi!" Rồi đi.',
        ['Anh ấy nói: "Đi thôi!"', "Rồi đi."],
    ),
    ('Hết rồi. "Đi thôi", cô nói.', ["Hết rồi.", '"Đi thôi", cô nói.']),
    ("– Chào anh. – Chào em!", ["– Chào anh.", "– Chào em!"]),
    ("Táo, lê, v.v. Sau đó về.", ["Táo, lê, v.v.", "Sau đó về."]),
    ("Thật sao?! Ừ.", ["Thật sao?!", "Ừ."]),
    ("Ông (sinh năm 1900.) Bà thì không.", ["Ông (sinh năm 1900.)", "Bà thì không."]),
    ("Đây là Đà Lạt. Đẹp lắm.", ["Đây là Đà Lạt.", "Đẹp lắm."]),
    ("không viết hoa. vẫn một câu.", ["không viết hoa. vẫn một câu."]),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_split_sentences(text: str, expected: list[str]) -> None:
    assert split_sentences(text) == expected


def test_split_is_lossless_up_to_whitespace() -> None:
    text = "Câu một. Câu hai! PGS.TS. An đến. Ồ... Thế à?"
    assert " ".join(split_sentences(text)) == text


def test_underthesea_is_optional() -> None:
    try:
        import underthesea  # noqa: F401
    except ImportError:
        with pytest.raises(ImportError):
            split_sentences("Câu một. Câu hai.", method="underthesea")
    else:  # pragma: no cover - only when the optional package is installed
        assert split_sentences("Câu một. Câu hai.", method="underthesea")
