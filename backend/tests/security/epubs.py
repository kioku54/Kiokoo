"""Hostile EPUBs, generated in memory (security review T3).

Every builder returns the bytes of an EPUB that tries to abuse the parser: external entities,
entity expansion, zip bombs, path traversal, deep nesting, amplification through the spine or
TOC, decompression-bomb images... Nothing here touches the disk.
"""

import io
import struct
import zipfile
from collections.abc import Mapping

from PIL import Image

from tests.fixtures.build_epubs import (
    CONTAINER_XML,
    Item,
    Ref,
    build_epub,
    nav_doc,
    nav_point,
    ncx_doc,
    opf,
    simple_metadata,
    xhtml,
)

NCX = "application/x-dtbncx+xml"


def one_chapter(
    chapter: str | bytes, *, metadata: str | None = None, **extra: str | bytes
) -> bytes:
    """An otherwise valid EPUB whose single spine document is ``chapter``."""
    files: dict[str, str | bytes] = {
        "OEBPS/content.opf": opf(
            metadata=metadata or simple_metadata(),
            items=[Item("c1", "c1.xhtml")],
            spine=[Ref("c1")],
        ),
        "OEBPS/c1.xhtml": chapter,
    }
    files.update({name.replace("__", "/"): data for name, data in extra.items()})
    return build_epub(files)


def with_opf(opf_text: str, files: Mapping[str, str | bytes] | None = None) -> bytes:
    return build_epub({"OEBPS/content.opf": opf_text, **(files or {})})


# -- XML entity attacks ------------------------------------------------------------------------


def xxe_chapter(file_url: str, net_url: str) -> bytes:
    doc = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html [
  <!ENTITY file SYSTEM "{file_url}">
  <!ENTITY net SYSTEM "{net_url}">
]>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head>
<body><p>Đoạn một &file; giữa &net; cuối.</p><p>Đoạn hai bình thường.</p></body></html>"""
    return one_chapter(doc)


def xxe_parameter_entity(net_url: str) -> bytes:
    doc = f"""<?xml version="1.0"?>
<!DOCTYPE html [<!ENTITY % pe SYSTEM "{net_url}"> %pe;]>
<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Nội dung chương.</p></body></html>"""
    return one_chapter(doc)


def external_dtd(net_url: str) -> bytes:
    doc = f"""<?xml version="1.0"?>
<!DOCTYPE html SYSTEM "{net_url}">
<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Nội dung &custom; chương.</p></body></html>"""
    return one_chapter(doc)


def xxe_in_opf(file_url: str, net_url: str) -> bytes:
    metadata = simple_metadata().replace("<dc:title>", "<dc:title>&file;&net;")
    text = opf(metadata=metadata, items=[Item("c1", "c1.xhtml")], spine=[Ref("c1")])
    doctype = (
        f'<!DOCTYPE package [<!ENTITY file SYSTEM "{file_url}"><!ENTITY net SYSTEM "{net_url}">]>'
    )
    text = text.replace("?>", "?>" + doctype, 1)
    return with_opf(text, {"OEBPS/c1.xhtml": xhtml("<p>Nội dung.</p>")})


def xxe_in_container(file_url: str) -> bytes:
    """container.xml pointing full-path at an entity that expands to a local file."""
    container = (
        f'<?xml version="1.0"?><!DOCTYPE c [<!ENTITY f SYSTEM "{file_url}">]>'
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="&f;" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", "<package/>")
        zf.writestr("OEBPS/other.opf", "<package/>")
    return buf.getvalue()


def xxe_in_ncx(file_url: str) -> bytes:
    ncx = ncx_doc(nav_point("p1", "&f;", "c1.xhtml")).replace(
        "?>", f'?><!DOCTYPE ncx [<!ENTITY f SYSTEM "{file_url}">]>', 1
    )
    items = [Item("ncx", "toc.ncx", NCX), Item("c1", "c1.xhtml")]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref("c1")], toc_id="ncx")
    return with_opf(text, {"OEBPS/toc.ncx": ncx, "OEBPS/c1.xhtml": xhtml("<p>Nội dung.</p>")})


def billion_laughs() -> bytes:
    entities = '<!ENTITY a "hahahahaha">' + "".join(
        f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">' for i in range(9)
    )
    doc = (
        f'<?xml version="1.0"?><!DOCTYPE html [{entities}]>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>&j;</p></body></html>'
    )
    return one_chapter(doc)


def billion_laughs_in_opf() -> bytes:
    entities = '<!ENTITY a "hahahahaha">' + "".join(
        f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">' for i in range(9)
    )
    metadata = simple_metadata().replace("<dc:title>", "<dc:title>&j;")
    text = opf(metadata=metadata, items=[Item("c1", "c1.xhtml")], spine=[Ref("c1")])
    text = text.replace("?>", f"?><!DOCTYPE package [{entities}]>", 1)
    return with_opf(text, {"OEBPS/c1.xhtml": xhtml("<p>Nội dung.</p>")})


def quadratic_blowup(size: int = 50_000, refs: int = 50_000) -> bytes:
    doc = (
        f'<?xml version="1.0"?><!DOCTYPE html [<!ENTITY a "{"x" * size}">]>'
        f'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>{"&a;" * refs}</p></body></html>'
    )
    return one_chapter(doc)


# -- Zip structure attacks ---------------------------------------------------------------------


def zip_bomb_entry(uncompressed: int) -> bytes:
    """One highly compressible chapter of ``uncompressed`` bytes (ratio ~1000:1)."""
    body = "<p>" + "a" * (uncompressed - 200) + "</p>"
    return one_chapter(xhtml(body))


def many_small_paragraphs(count: int) -> bytes:
    """Markup with ``count`` elements: tiny compressed, huge as a parsed tree."""
    return one_chapter(xhtml("<p>ab</p>" * count))


def too_many_entries(count: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        for i in range(count):
            zf.writestr(f"x/{i}", b"")
    return buf.getvalue()


def lying_sizes(actual: int = 2_000_000, declared: int = 100) -> bytes:
    """A chapter whose local and central headers declare a much smaller size than its data."""
    data = bytearray(one_chapter(xhtml("<p>" + "x" * actual + "</p>")))
    target = b"OEBPS/c1.xhtml"
    info = zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo(target.decode())
    struct.pack_into("<I", data, info.header_offset + 22, declared)
    pos = data.find(b"PK\x01\x02")
    while pos != -1:
        name_len = struct.unpack_from("<H", data, pos + 28)[0]
        if bytes(data[pos + 46 : pos + 46 + name_len]) == target:
            struct.pack_into("<I", data, pos + 24, declared)
        pos = data.find(b"PK\x01\x02", pos + 4)
    return bytes(data)


def huge_declared_size() -> bytes:
    """Central directory claims a 3 GB chapter."""
    data = bytearray(one_chapter(xhtml("<p>nhỏ</p>")))
    pos = data.find(b"PK\x01\x02")
    while pos != -1:
        name_len = struct.unpack_from("<H", data, pos + 28)[0]
        if bytes(data[pos + 46 : pos + 46 + name_len]) == b"OEBPS/c1.xhtml":
            struct.pack_into("<I", data, pos + 24, 3_000_000_000)
        pos = data.find(b"PK\x01\x02", pos + 4)
    return bytes(data)


def traversal_hrefs(hrefs: list[str]) -> bytes:
    """Manifest, spine, nav and cover pointing outside the archive in every spelling."""
    items = [Item("nav", "nav.xhtml", properties="nav"), Item("c1", "c1.xhtml")]
    items += [Item(f"evil{i}", href) for i, href in enumerate(hrefs)]
    items += [Item("cov", hrefs[0], "image/jpeg", properties="cover-image")]
    spine = [Ref(f"evil{i}") for i in range(len(hrefs))] + [Ref("c1")]
    ol = "<ol>" + "".join(f'<li><a href="{h}">Evil {i}</a></li>' for i, h in enumerate(hrefs))
    ol += '<li><a href="c1.xhtml">Chương 1</a></li></ol>'
    metadata = simple_metadata() + '\n    <meta name="cover" content="' + hrefs[0] + '"/>'
    text = opf(
        metadata=metadata,
        items=items,
        spine=spine,
        guide=f'<guide><reference type="cover" href="{hrefs[0]}"/></guide>',
    )
    return with_opf(
        text,
        {"OEBPS/nav.xhtml": nav_doc(ol), "OEBPS/c1.xhtml": xhtml("<p>Nội dung thật.</p>")},
    )


def special_entries() -> bytes:
    """Symlink entry, duplicate names, a nested zip, absolute and backslash names."""
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML.format(opf_path="OEBPS/content.opf"))
        items = [
            Item("c1", "c1.xhtml"),
            Item("link", "link.xhtml"),
            Item("z", "inner.epub", "application/epub+zip"),
        ]
        zf.writestr(
            "OEBPS/content.opf",
            opf(metadata=simple_metadata(), items=items, spine=[Ref("link"), Ref("z"), Ref("c1")]),
        )
        link = zipfile.ZipInfo("OEBPS/link.xhtml")
        link.external_attr = (0o120777 << 16) | 0x20  # symlink
        zf.writestr(link, "/etc/passwd")
        with_warning = zipfile.ZipInfo("OEBPS/c1.xhtml")
        zf.writestr(with_warning, xhtml("<p>Bản đầu.</p>"))
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            zf.writestr("OEBPS/c1.xhtml", xhtml("<p>Bản sau.</p>"))  # duplicate name
        zf.writestr("OEBPS/inner.epub", inner.getvalue())
        zf.writestr("/etc/passwd", "root:x:0:0:fake")
        zf.writestr("..\\..\\evil.xhtml", xhtml("<p>evil</p>"))
    return buf.getvalue()


# -- Markup structure attacks ------------------------------------------------------------------


def deep_nesting(depth: int, tag: str = "div", well_formed: bool = True) -> bytes:
    if well_formed:
        body = f"<{tag}>" * depth + "<p>Sâu thẳm.</p>" + f"</{tag}>" * depth
        return one_chapter(xhtml(body))
    return one_chapter(b"<html><body>" + f"<{tag}>".encode() * depth + "Sâu thẳm.".encode())


def deep_toc(depth: int) -> bytes:
    """Nav list nested ``depth`` levels deep."""
    ol = "<ol><li><span>x</span>" * depth + '<ol><li><a href="c1.xhtml">C</a></li></ol>'
    ol += "</li></ol>" * depth
    items = [Item("nav", "nav.xhtml", properties="nav"), Item("c1", "c1.xhtml")]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref("c1")])
    return with_opf(text, {"OEBPS/nav.xhtml": nav_doc(ol), "OEBPS/c1.xhtml": xhtml("<p>Một.</p>")})


def deep_ncx(depth: int) -> bytes:
    point = nav_point("leaf", "Lá", "c1.xhtml")
    for i in range(depth):
        point = f'<navPoint id="p{i}"><navLabel><text>N{i}</text></navLabel>{point}</navPoint>'
    items = [Item("ncx", "toc.ncx", NCX), Item("c1", "c1.xhtml")]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref("c1")], toc_id="ncx")
    return with_opf(text, {"OEBPS/toc.ncx": ncx_doc(point), "OEBPS/c1.xhtml": xhtml("<p>Một.</p>")})


def giant_text_node(chars: int) -> bytes:
    return one_chapter(xhtml("<p>" + "ừ" * chars + "</p>"))


def bad_encodings() -> bytes:
    raw = (
        b'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body>'
        b"<p>caf\xe9 \xff\xfe ok \xed\xa0\x80 \xc0\xaf</p><p>NUL\x00here &#0; &#1; \x01\x1b[31m</p>"
        b"</body></html>"
    )
    latin = '<?xml version="1.0" encoding="iso-8859-1"?><html><body><p>café</p></body></html>'
    utf16 = xhtml("<p>Chương UTF-16.</p>").replace('encoding="UTF-8"', 'encoding="UTF-16"')
    items = [Item("c1", "c1.xhtml"), Item("c2", "c2.xhtml"), Item("c3", "c3.xhtml")]
    metadata = simple_metadata().replace("<dc:title>", "<dc:title>&#0;\x00\x01T\x1b")
    text = opf(metadata=metadata, items=items, spine=[Ref("c1"), Ref("c2"), Ref("c3")])
    return with_opf(
        text,
        {
            "OEBPS/c1.xhtml": raw,
            "OEBPS/c2.xhtml": latin.encode("latin-1"),
            "OEBPS/c3.xhtml": utf16.encode("utf-16"),
        },
    )


def malformed_package_files() -> list[bytes]:
    """OPF / NCX / nav that are broken in assorted ways; each must parse or fail cleanly."""
    ch = {"OEBPS/c1.xhtml": xhtml("<p>Nội dung.</p>")}
    items = [Item("c1", "c1.xhtml")]
    cases = [
        with_opf("<package", ch),
        with_opf("\x00\x00\x00", ch),
        with_opf(
            '<package version="3.0"><manifest><item/><item id="" href=""/></manifest>'
            '<spine><itemref/><itemref idref="nope"/></spine></package>',
            ch,
        ),
        with_opf(opf(metadata="<<<>>>", items=items, spine=[Ref("c1")]), ch),
        with_opf(
            opf(
                metadata=simple_metadata(),
                items=[*items, Item("ncx", "toc.ncx", NCX)],
                spine=[Ref("c1")],
                toc_id="ncx",
            ),
            {**ch, "OEBPS/toc.ncx": "<ncx><navMap><navPoint><content src='::::'/>"},
        ),
        with_opf(
            opf(
                metadata=simple_metadata(),
                items=[*items, Item("nav", "nav.xhtml", properties="nav")],
                spine=[Ref("c1")],
            ),
            {**ch, "OEBPS/nav.xhtml": "<nav epub:type='toc'><ol><li><a href='#'>"},
        ),
        with_opf(
            opf(
                metadata=simple_metadata(),
                items=[*items, Item("nav", "c1.xhtml", properties="nav")],
                spine=[Ref("c1")],
            ),
            ch,  # the nav is the chapter itself (self-referencing TOC)
        ),
    ]
    return cases


def toc_entries(count: int, *, same_target: bool = False, paragraph: str = "") -> bytes:
    """A nav with ``count`` entries, each to its own anchor or all to the same document."""
    if same_target:
        body = paragraph
        links = "".join(f'<li><a href="c1.xhtml">C{i}</a></li>' for i in range(count))
    else:
        body = "".join(f'<h2 id="a{i}">T{i}</h2><p>Đoạn {i}.</p>' for i in range(count))
        links = "".join(f'<li><a href="c1.xhtml#a{i}">C{i}</a></li>' for i in range(count))
    items = [Item("nav", "nav.xhtml", properties="nav"), Item("c1", "c1.xhtml")]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref("c1")])
    return with_opf(
        text, {"OEBPS/nav.xhtml": nav_doc(f"<ol>{links}</ol>"), "OEBPS/c1.xhtml": xhtml(body)}
    )


def repeated_spine(times: int, paragraph: str) -> bytes:
    text = opf(
        metadata=simple_metadata(), items=[Item("c1", "c1.xhtml")], spine=[Ref("c1")] * times
    )
    return with_opf(text, {"OEBPS/c1.xhtml": xhtml(paragraph)})


def many_manifest_aliases(times: int, paragraph: str) -> bytes:
    """``times`` manifest ids for the same file, all in the spine."""
    items = [Item(f"c{i}", "c1.xhtml") for i in range(times)]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref(f"c{i}") for i in range(times)])
    return with_opf(text, {"OEBPS/c1.xhtml": xhtml(paragraph)})


# -- Images -----------------------------------------------------------------------------------


def png_bomb(width: int, height: int) -> bytes:
    """A 1-bit PNG: a few KB on disk, width*height pixels once decoded."""
    saved = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        img = Image.new("1", (width, height), 0)
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue()
    finally:
        Image.MAX_IMAGE_PIXELS = saved


def with_cover(image: bytes, href: str = "cover.png", media_type: str = "image/png") -> bytes:
    items = [Item("c1", "c1.xhtml"), Item("cover", href, media_type, properties="cover-image")]
    text = opf(metadata=simple_metadata(), items=items, spine=[Ref("c1")])
    return with_opf(text, {"OEBPS/c1.xhtml": xhtml("<p>Nội dung.</p>"), f"OEBPS/{href}": image})


SVG_WITH_SCRIPT = b"""<?xml version="1.0"?>
<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" onload="alert(1)">
<script>alert(document.domain)</script><rect width="100" height="100"/></svg>"""

# A file that is a valid GIF and an HTML/JS payload at the same time.
GIF_HTML_POLYGLOT = (
    b"GIF89a/*\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01"
    b"\x00\x00\x02\x02D\x01\x00;*/=1;<script>alert(1)</script>"
)
