"""Build small test EPUBs in memory.

The zip is written by hand (not with ebooklib) so each fixture controls exactly the OPF, nav,
NCX and XHTML it contains. All text is short, invented Vietnamese — no copyrighted material.
"""

import io
import unicodedata
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from PIL import Image

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="{opf_path}" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

XHTML_MEDIA = "application/xhtml+xml"
NCX_MEDIA = "application/x-dtbncx+xml"


@dataclass(frozen=True)
class Item:
    id: str
    href: str
    media_type: str = XHTML_MEDIA
    properties: str | None = None


@dataclass(frozen=True)
class Ref:
    idref: str
    linear: bool = True


def build_epub(
    files: Mapping[str, str | bytes],
    *,
    opf_path: str = "OEBPS/content.opf",
    mimetype: str | None = "application/epub+zip",
    container: bool = True,
) -> bytes:
    """Zip the given files into an EPUB (mimetype first and stored, like the spec requires)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if mimetype is not None:
            zf.writestr(zipfile.ZipInfo("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
        if container:
            zf.writestr("META-INF/container.xml", CONTAINER_XML.format(opf_path=opf_path))
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def opf(
    *,
    metadata: str,
    items: Iterable[Item],
    spine: Iterable[Ref],
    version: Literal["2.0", "3.0"] = "3.0",
    toc_id: str | None = None,
    guide: str = "",
) -> str:
    manifest = "\n".join(
        f'    <item id="{i.id}" href="{i.href}" media-type="{i.media_type}"'
        + (f' properties="{i.properties}"' if i.properties else "")
        + "/>"
        for i in items
    )
    refs = "\n".join(
        f'    <itemref idref="{r.idref}"' + ("" if r.linear else ' linear="no"') + "/>"
        for r in spine
    )
    toc_attr = f' toc="{toc_id}"' if toc_id else ""
    guide_xml = f"  <guide>\n{guide}\n  </guide>\n" if guide else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
{metadata}
  </metadata>
  <manifest>
{manifest}
  </manifest>
  <spine{toc_attr}>
{refs}
  </spine>
{guide_xml}</package>
"""


def simple_metadata(title: str = "Sách mẫu", language: str = "vi") -> str:
    return (
        '    <dc:identifier id="uid">'
        "urn:uuid:0d6f3a52-1f0b-4c55-9d7e-6a2c1b3e4f50</dc:identifier>\n"
        f"    <dc:title>{title}</dc:title>\n"
        f"    <dc:language>{language}</dc:language>"
    )


def xhtml(body: str, title: str = "") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>{title}</title></head>
<body>
{body}
</body>
</html>
"""


def nav_doc(toc_ol: str, extra_navs: str = "") -> str:
    return xhtml(f'{extra_navs}\n<nav epub:type="toc" id="toc"><h1>Mục lục</h1>\n{toc_ol}\n</nav>')


def ncx_doc(nav_points: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="x"/></head>
  <docTitle><text>Sách mẫu</text></docTitle>
  <navMap>
{nav_points}
  </navMap>
</ncx>
"""


def nav_point(point_id: str, label: str, src: str, children: str = "") -> str:
    return (
        f'<navPoint id="{point_id}"><navLabel><text>{label}</text></navLabel>'
        f'<content src="{src}"/>{children}</navPoint>'
    )


def image_bytes(width: int, height: int, fmt: str = "PNG", mode: str = "RGBA") -> bytes:
    color: tuple[int, ...] = (200, 30, 30, 128) if mode == "RGBA" else (30, 120, 200)
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


# -- (1) EPUB 2 with toc.ncx --------------------------------------------------------------


def epub2_ncx() -> bytes:
    chapters = [
        (
            "ch01",
            "Chương 1: Khởi đầu",
            ["Sáng sớm, làng quê còn chìm trong sương.", "Con đường đất đỏ dẫn ra cánh đồng."],
        ),
        ("ch02", "Chương 2: Bến sông", ["Chiếc đò nhỏ chờ khách bên bến."]),
        ("ch03", "Chương 3: Trở về", ["Chiều tối, mọi người trở về nhà.", "Bếp lửa hồng ấm áp."]),
    ]
    files: dict[str, str | bytes] = {
        "OEBPS/Text/title.xhtml": xhtml("<h1>Sách mẫu</h1><p>Trang tên sách.</p>"),
    }
    items = [Item("ncx", "toc.ncx", NCX_MEDIA), Item("title", "Text/title.xhtml")]
    spine = [Ref("title")]
    points = []
    for i, (cid, title, paras) in enumerate(chapters, start=1):
        body = f"<h1>{title}</h1>" + "".join(f"<p>{p}</p>" for p in paras)
        files[f"OEBPS/Text/{cid}.xhtml"] = xhtml(body, title)
        items.append(Item(cid, f"Text/{cid}.xhtml"))
        spine.append(Ref(cid))
        points.append(nav_point(f"np{i}", title, f"Text/{cid}.xhtml"))
    files["OEBPS/toc.ncx"] = ncx_doc("\n".join(points))
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(), items=items, spine=spine, version="2.0", toc_id="ncx"
    )
    return build_epub(files)


# -- (2) EPUB 3 with nav (and a conflicting NCX that must be ignored) -----------------------


def epub3_nav() -> bytes:
    toc_ol = """<ol>
  <li><a href="Text/ch01.xhtml">Một</a></li>
  <li><a href="Text/ch02.xhtml">Hai</a></li>
</ol>"""
    landmarks = (
        '<nav epub:type="landmarks"><ol><li><a href="Text/ch02.xhtml">Bắt đầu</a></li></ol></nav>'
    )
    files: dict[str, str | bytes] = {
        "OEBPS/nav.xhtml": nav_doc(toc_ol, extra_navs=landmarks),
        "OEBPS/toc.ncx": ncx_doc(nav_point("n1", "NCX cũ", "Text/ch01.xhtml")),
        "OEBPS/Text/ch01.xhtml": xhtml("<h1>Một</h1><p>Mưa phùn tháng Giêng.</p>"),
        "OEBPS/Text/ch02.xhtml": xhtml("<h1>Hai</h1><p>Nắng hạ vàng ươm.</p>"),
    }
    items = [
        Item("nav", "nav.xhtml", properties="nav"),
        Item("ncx", "toc.ncx", NCX_MEDIA),
        Item("ch01", "Text/ch01.xhtml"),
        Item("ch02", "Text/ch02.xhtml"),
    ]
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(),
        items=items,
        spine=[Ref("nav"), Ref("ch01"), Ref("ch02")],
        toc_id="ncx",
    )
    return build_epub(files)


# -- (3) nested parts → group_title --------------------------------------------------------


def epub3_nested_parts() -> bytes:
    toc_ol = """<ol>
  <li><a href="Text/part1.xhtml">Phần I: Mùa xuân</a>
    <ol>
      <li><a href="Text/ch01.xhtml">Chương 1</a></li>
      <li><a href="Text/ch02.xhtml">Chương 2</a></li>
    </ol>
  </li>
  <li><span>Phần II: Mùa hạ</span>
    <ol>
      <li><a href="Text/book1.xhtml">Quyển 1</a>
        <ol><li><a href="Text/ch03.xhtml">Chương 3</a></li></ol>
      </li>
    </ol>
  </li>
  <li><a href="Text/epilogue.xhtml">Lời kết</a></li>
</ol>"""
    docs = {
        "part1": "<h1>Phần I</h1><p>Mùa xuân đến rồi.</p>",
        "ch01": "<h2>Chương 1</h2><p>Hoa đào nở.</p>",
        "ch02": "<h2>Chương 2</h2><p>Chim én bay về.</p>",
        "book1": "<h1>Quyển 1</h1>",
        "ch03": "<h2>Chương 3</h2><p>Ve kêu râm ran.</p>",
        "epilogue": "<h2>Lời kết</h2><p>Hết.</p>",
    }
    files: dict[str, str | bytes] = {"OEBPS/nav.xhtml": nav_doc(toc_ol)}
    items = [Item("nav", "nav.xhtml", properties="nav")]
    spine = []
    for doc_id, body in docs.items():
        files[f"OEBPS/Text/{doc_id}.xhtml"] = xhtml(body)
        items.append(Item(doc_id, f"Text/{doc_id}.xhtml"))
        spine.append(Ref(doc_id))
    files["OEBPS/content.opf"] = opf(metadata=simple_metadata(), items=items, spine=spine)
    return build_epub(files)


# -- (4) several chapters in one XHTML file, separated by anchors --------------------------


def epub2_anchors_one_file() -> bytes:
    body = """<p>Lời nói đầu không có trong mục lục.</p>
<h2 id="c1">Chương 1</h2>
<p>Đoạn một.</p>
<div id="c2"><h2>Chương 2</h2><p>Đoạn hai.</p></div>
<p>Đoạn hai tiếp theo. <a id="c3"/></p>
<h2>Chương 3</h2>
<p>Cuối chương ba.<a id="c4"/>Đầu chương bốn.</p>
<p>Đoạn bốn.</p>"""
    points = "\n".join(
        nav_point(f"np{n}", f"Chương {n}", f"Text/all.xhtml#c{n}") for n in range(1, 5)
    )
    files: dict[str, str | bytes] = {
        "OEBPS/Text/all.xhtml": xhtml(body),
        "OEBPS/toc.ncx": ncx_doc(points),
    }
    items = [Item("ncx", "toc.ncx", NCX_MEDIA), Item("all", "Text/all.xhtml")]
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(), items=items, spine=[Ref("all")], version="2.0", toc_id="ncx"
    )
    return build_epub(files)


# -- (5) one chapter spanning several spine files; linear="no" handling with a TOC ----------


def epub3_chapter_spans_files() -> bytes:
    toc_ol = """<ol>
  <li><a href="Text/ch1a.xhtml">Chương 1</a></li>
  <li><a href="Text/ch2.xhtml#c2">Chương 2</a></li>
  <li><a href="Text/appendix.xhtml">Phụ lục</a></li>
</ol>"""
    files: dict[str, str | bytes] = {
        "OEBPS/nav.xhtml": nav_doc(toc_ol),
        "OEBPS/Text/ch1a.xhtml": xhtml("<h1>Chương 1</h1><p>Phần đầu.</p>"),
        "OEBPS/Text/ch1b.xhtml": xhtml("<p>Phần giữa.</p>"),
        "OEBPS/Text/notes.xhtml": xhtml("<p>Ghi chú không tuyến tính.</p>"),
        "OEBPS/Text/ch2.xhtml": xhtml(
            '<p>Phần cuối chương một.</p><h1 id="c2">Chương 2</h1><p>Nội dung hai.</p>'
        ),
        "OEBPS/Text/appendix.xhtml": xhtml("<h1>Phụ lục</h1><p>Bảng tra cứu.</p>"),
    }
    ids = ["ch1a", "ch1b", "notes", "ch2", "appendix"]
    items = [Item("nav", "nav.xhtml", properties="nav")] + [Item(i, f"Text/{i}.xhtml") for i in ids]
    spine = [
        Ref("ch1a"),
        Ref("ch1b"),
        Ref("notes", linear=False),
        Ref("ch2"),
        Ref("appendix", linear=False),
    ]
    files["OEBPS/content.opf"] = opf(metadata=simple_metadata(), items=items, spine=spine)
    return build_epub(files)


# -- (6) no TOC at all: spine documents are chapters ---------------------------------------


def epub2_no_toc() -> bytes:
    files: dict[str, str | bytes] = {
        "OEBPS/Text/cover.xhtml": xhtml('<div><img src="../Images/c.png" alt="Bìa"/></div>'),
        "OEBPS/Text/intro.xhtml": xhtml(
            "<h1>Lời giới thiệu</h1><p>Cuốn sách nhỏ.</p>", title="Sách mẫu"
        ),
        "OEBPS/Text/notes.xhtml": xhtml("<p>Ghi chú ẩn.</p>", title="Ghi chú"),
        "OEBPS/Text/story.xhtml": xhtml("<p>Ngày xửa ngày xưa.</p>", title="Truyện ngắn"),
        "OEBPS/Text/end.xhtml": xhtml("<p>Hết truyện.</p>", title="Sách mẫu"),
        "OEBPS/Images/c.png": image_bytes(10, 10),
    }
    ids = ["cover", "intro", "notes", "story", "end"]
    items = [Item(i, f"Text/{i}.xhtml") for i in ids] + [Item("c", "Images/c.png", "image/png")]
    spine = [Ref("cover"), Ref("intro"), Ref("notes", linear=False), Ref("story"), Ref("end")]
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(), items=items, spine=spine, version="2.0"
    )
    return build_epub(files)


# -- (7) metadata-rich books ---------------------------------------------------------------

ISBN13 = "9786041234567"  # valid checksum, invented
ISBN10 = "6041234567"  # valid checksum, invented


def one_chapter_files() -> tuple[dict[str, str | bytes], list[Item], list[Ref]]:
    files: dict[str, str | bytes] = {
        "OEBPS/Text/ch01.xhtml": xhtml("<h1>Chương 1</h1><p>Nội dung.</p>"),
    }
    return files, [Item("ch01", "Text/ch01.xhtml")], [Ref("ch01")]


def epub2_metadata_rich() -> bytes:
    description = (
        "&lt;p&gt;Một câu chuyện &lt;b&gt;cảm động&lt;/b&gt; về làng quê.&lt;/p&gt;"
        "&lt;p&gt;Đoạn thứ hai.&lt;/p&gt;"
    )
    uuid = "urn:uuid:12345678-1234-1234-1234-123456789012"
    metadata = f"""    <dc:identifier opf:scheme="uuid">{uuid}</dc:identifier>
    <dc:identifier id="uid" opf:scheme="ISBN">978-604-1-23456-7</dc:identifier>
    <dc:title>Mùa hoa gạo</dc:title>
    <dc:creator opf:role="aut" opf:file-as="An, Nguyễn Văn">Nguyễn Văn An</dc:creator>
    <dc:creator opf:role="aut">Trần Thị Bình</dc:creator>
    <dc:creator opf:role="trl">Lê Văn Dịch</dc:creator>
    <dc:language>vi</dc:language>
    <dc:description>{description}</dc:description>
    <dc:publisher>Nhà xuất bản Mẫu</dc:publisher>
    <dc:date opf:event="modification">2021-01-01</dc:date>
    <dc:date opf:event="publication">2019-05-20T00:00:00+00:00</dc:date>
    <dc:subject>Tiểu thuyết; Lịch sử</dc:subject>
    <dc:subject>Văn học Việt Nam</dc:subject>
    <dc:subject>tiểu thuyết</dc:subject>
    <meta name="calibre:series" content="Làng quê"/>
    <meta name="calibre:series_index" content="2"/>
    <meta name="cover" content="cover-img"/>"""
    files, items, spine = one_chapter_files()
    files["OEBPS/Images/cover.png"] = image_bytes(2000, 1500)
    items.append(Item("cover-img", "Images/cover.png", "image/png"))
    files["OEBPS/content.opf"] = opf(metadata=metadata, items=items, spine=spine, version="2.0")
    return build_epub(files)


def epub3_metadata_refines() -> bytes:
    metadata = f"""    <dc:identifier id="uid">urn:isbn:{ISBN10}</dc:identifier>
    <dc:title id="t1">Tập hai</dc:title>
    <meta refines="#t1" property="title-type">subtitle</meta>
    <dc:title id="t2">Sông Hồng</dc:title>
    <meta refines="#t2" property="title-type">main</meta>
    <dc:creator id="cr1">Phạm Minh Châu</dc:creator>
    <meta refines="#cr1" property="role" scheme="marc:relators">aut</meta>
    <dc:creator id="cr2">Đỗ Hoạ Sĩ</dc:creator>
    <meta refines="#cr2" property="role" scheme="marc:relators">ill</meta>
    <dc:language>vi-VN</dc:language>
    <dc:description>Mô tả   không có HTML.</dc:description>
    <meta property="belongs-to-collection" id="col1">Ký sự</meta>
    <meta refines="#col1" property="collection-type">series</meta>
    <meta refines="#col1" property="group-position">1.5</meta>
    <meta property="dcterms:modified">2024-03-01T00:00:00Z</meta>"""
    files, items, spine = one_chapter_files()
    files["OEBPS/Images/front.jpg"] = image_bytes(800, 600, fmt="JPEG", mode="RGB")
    items.append(Item("front", "Images/front.jpg", "image/jpeg", properties="cover-image"))
    files["OEBPS/content.opf"] = opf(metadata=metadata, items=items, spine=spine)
    return build_epub(files)


def epub2_guide_cover_no_title() -> bytes:
    metadata = """    <dc:identifier id="uid">9786041234568</dc:identifier>
    <dc:language>vi</dc:language>"""
    files, items, spine = one_chapter_files()
    files["OEBPS/Text/bia.xhtml"] = xhtml('<div><img src="../Images/bia.jpg" alt=""/></div>')
    files["OEBPS/Images/bia.jpg"] = image_bytes(1600, 2400, fmt="JPEG", mode="RGB")
    items += [Item("page1", "Text/bia.xhtml"), Item("img1", "Images/bia.jpg", "image/jpeg")]
    guide = '    <reference type="cover" title="Bìa" href="Text/bia.xhtml"/>'
    files["OEBPS/content.opf"] = opf(
        metadata=metadata, items=items, spine=[Ref("page1"), *spine], version="2.0", guide=guide
    )
    return build_epub(files)


# -- (8) footnote markers, images, scripts, Vietnamese numbers and dates --------------------

NFD_SENTENCE = unicodedata.normalize("NFD", "Tiếng Việt được chuẩn hoá NFC.")


def epub3_footnotes_numbers() -> bytes:
    body = f"""<h1>Chương 1<sup>*</sup></h1>
<p>Ngày 2/9/1945, lúc 14h30, có 1.000.000 người<a epub:type="noteref" href="#fn1">1</a> tham dự.</p>
<p><img src="../Images/pic.png" alt="Ảnh minh hoạ"/></p>
<p>Giá vé là 50.000đ, tăng 12,5% so với năm 2020<sup>2</sup>.</p>
<p>Ông nói: “Tôi đến TP. HCM lúc 7:15”<a href="#fn3">[3]</a>.</p>
<p>Thơ:<br/>Dòng một<br/>Dòng hai</p>
<script>var x = 1;</script><style>p {{ color: red; }}</style>
<p>Khoảng&nbsp;trắng    thừa
   và xuống dòng.</p>
<ul><li>Mục một</li><li>Mục <em>hai</em></li></ul>
<blockquote><p>Trích dẫn.</p></blockquote>
<p>{NFD_SENTENCE}</p>
<p hidden="hidden">Đoạn ẩn.</p>
<aside epub:type="footnote" id="fn1"><p>Chú thích một.</p></aside>"""
    toc_ol = '<ol><li><a href="Text/ch01.xhtml">Chương 1</a></li></ol>'
    files: dict[str, str | bytes] = {
        "OEBPS/nav.xhtml": nav_doc(toc_ol),
        "OEBPS/Text/ch01.xhtml": xhtml(body),
        "OEBPS/Images/pic.png": image_bytes(20, 20),
    }
    items = [
        Item("nav", "nav.xhtml", properties="nav"),
        Item("ch01", "Text/ch01.xhtml"),
        Item("pic", "Images/pic.png", "image/png"),
    ]
    files["OEBPS/content.opf"] = opf(metadata=simple_metadata(), items=items, spine=[Ref("ch01")])
    return build_epub(files)


# -- (9) invalid inputs --------------------------------------------------------------------


def not_a_zip() -> bytes:
    return b"Day khong phai la file EPUB.\n"


def zip_not_epub() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("readme.txt", "hello")
    return buf.getvalue()


def epub_missing_opf() -> bytes:
    return build_epub({"OEBPS/Text/ch01.xhtml": xhtml("<p>x</p>")})


def epub_with_drm() -> bytes:
    encryption = """<?xml version="1.0"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
    <enc:CipherData><enc:CipherReference URI="OEBPS/Text/ch01.xhtml"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
    files, items, spine = one_chapter_files()
    files["META-INF/encryption.xml"] = encryption
    files["OEBPS/content.opf"] = opf(metadata=simple_metadata(), items=items, spine=spine)
    return build_epub(files)


def epub_font_obfuscation_only() -> bytes:
    encryption = """<?xml version="1.0"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <enc:CipherData><enc:CipherReference URI="OEBPS/Fonts/a.otf"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
    files, items, spine = one_chapter_files()
    files["META-INF/encryption.xml"] = encryption
    files["OEBPS/content.opf"] = opf(metadata=simple_metadata(), items=items, spine=spine)
    return build_epub(files)


def epub_without_text() -> bytes:
    files: dict[str, str | bytes] = {
        "OEBPS/Text/cover.xhtml": xhtml('<div><img src="../Images/c.png" alt="Bìa"/></div>'),
        "OEBPS/Images/c.png": image_bytes(10, 10),
    }
    items = [Item("cover", "Text/cover.xhtml"), Item("c", "Images/c.png", "image/png")]
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(), items=items, spine=[Ref("cover")], version="2.0"
    )
    return build_epub(files)
