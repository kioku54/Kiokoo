from app.ingest.html_text import (
    extract_document,
    html_to_blocks,
    html_to_plain_text,
    normalize_text,
    parse_html,
)
from app.ingest.model import Block


def xhtml(body: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        f"<head><title>T</title></head><body>{body}</body></html>"
    )


def test_headings_and_paragraphs() -> None:
    blocks = html_to_blocks(xhtml("<h1>Tựa</h1><p>Một <b>hai</b> ba.</p><h3>Mục</h3>"))
    assert blocks == [
        Block("heading", "Tựa"),
        Block("paragraph", "Một hai ba."),
        Block("heading", "Mục"),
    ]


def test_div_text_and_tail_text_become_separate_paragraphs() -> None:
    blocks = html_to_blocks(xhtml("<div>Trước<p>Giữa</p>Sau</div>"))
    assert [b.text for b in blocks] == ["Trước", "Giữa", "Sau"]


def test_noterefs_sup_and_bracket_links_are_dropped() -> None:
    body = (
        '<p>A<a epub:type="noteref" href="#n1">1</a> B<sup>12</sup> C<a href="#n2">[2]</a>'
        ' D<span role="doc-noteref">*</span> E<sup>th</sup> <a href="x.xhtml">liên kết</a>.</p>'
    )
    assert html_to_blocks(xhtml(body)) == [Block("paragraph", "A B C D Eth liên kết.")]


def test_note_backlinks_dropped() -> None:
    body = (
        '<ol><li epub:type="footnote"><span><a href="#r1" rel="mw:referencedBy">'
        "<span>↑</span></a></span> <i>Hai tám</i>: mười sáu tuổi</li>"
        '<li>Ghi chú. <a href="ch1.xhtml#r2" epub:type="backlink" role="doc-backlink">↩</a></li>'
        "</ol>"
    )
    assert [b.text for b in html_to_blocks(xhtml(body))] == [
        "Hai tám: mười sáu tuổi",
        "Ghi chú.",
    ]


def test_verse_line_numbers_and_page_numbers_dropped() -> None:
    # Markup shapes seen in Wikisource (vi) poems and in EPUBs with printed page numbers.
    body = (
        '<div class="poem"><p>'
        '<span title="Số thứ tự"><span id="dong5"/>'
        '<span style="position:absolute; margin-left:-10em">5</span></span>'
        "Lạ gì bỉ sắc tư phong,<br/>"
        "Trời xanh quen thói má hồng đánh ghen."
        '<span style="display:inline-block"/><span style="color:#2E8B57" id="dong10">10</span>'
        "<br/>"
        'Trải qua một cuộc bể dâu,<span class="linenum">15</span><br/>'
        'Những điều trông thấy<span epub:type="pagebreak" id="p3">3</span> mà đau đớn lòng.'
        "</p></div>"
    )
    assert [b.text for b in html_to_blocks(xhtml(body))] == [
        "Lạ gì bỉ sắc tư phong,",
        "Trời xanh quen thói má hồng đánh ghen.",
        "Trải qua một cuộc bể dâu,",
        "Những điều trông thấy mà đau đớn lòng.",
    ]


def test_numbers_that_are_text_are_kept() -> None:
    body = (
        '<p>Nhà số <span id="dong7">244</span>, <span class="num">12</span> giờ,'
        ' <b>1936</b>, <span style="float:left">Năm</span>.</p>'
    )
    assert html_to_blocks(xhtml(body)) == [Block("paragraph", "Nhà số 244, 12 giờ, 1936, Năm.")]


def test_images_scripts_styles_hidden_and_footnote_bodies_dropped() -> None:
    body = (
        '<p><img src="a.png" alt="ảnh"/>Chữ</p><script>x()</script><style>p{}</style>'
        '<svg><text>vẽ</text></svg><p style="display: none">Ẩn</p>'
        '<aside epub:type="footnote"><p>Chú thích</p></aside><p>Hết</p>'
    )
    assert [b.text for b in html_to_blocks(xhtml(body))] == ["Chữ", "Hết"]


def test_html_entities_in_xhtml_and_whitespace() -> None:
    blocks = html_to_blocks(xhtml("<p>Một&nbsp;hai&hellip;   ba\n\tbốn&amp;năm</p>"))
    assert blocks == [Block("paragraph", "Một hai… ba bốn&năm")]


def test_malformed_html_falls_back_to_lenient_parser() -> None:
    blocks = html_to_blocks("<html><body><p>Một<p>Hai<br>Ba</body>")
    assert [b.text for b in blocks] == ["Một", "Hai", "Ba"]


def test_anchor_offsets() -> None:
    soup = parse_html(xhtml('<p>Một</p><h2 id="a">Hai</h2><p>Ba<a id="b"/>Bốn</p><p id="c"/>'))
    doc = extract_document(soup, {"a", "b", "c"})
    assert [b.text for b in doc.blocks] == ["Một", "Hai", "Ba", "Bốn"]
    assert doc.anchors == {"a": 1, "b": 3, "c": 4}
    assert doc.title == "T"


def test_normalize_text_nfc_and_invisible_characters() -> None:
    decomposed = "Vie\u0302\u0323t\u00ad Nam\u200b"
    assert normalize_text(decomposed) == "Việt Nam"
    assert normalize_text("\u200eKhiếu nại\u200f") == "Khiếu nại"  # bidi marks


def test_html_to_plain_text() -> None:
    assert html_to_plain_text("<p>Một <i>hai</i></p><p>Ba</p>") == "Một hai\n\nBa"
    assert html_to_plain_text("  Không   có thẻ ") == "Không có thẻ"
