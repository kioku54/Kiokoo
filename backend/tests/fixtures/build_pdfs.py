"""Small PDFs and TXT files built in memory for the PDF/TXT ingest tests.

PDFs are written by hand (no font file needed): text uses a Type0 font with Identity-H
encoding and a ``/ToUnicode`` CMap, so any Unicode text (Vietnamese included) has a real,
extractable text layer, the same way PDF producers embed subset fonts. Outlines, the info
dictionary and encryption are added with pypdf's writer.
"""

import io
import unicodedata
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import IndirectObject

PAGE_W, PAGE_H = 595, 842
TOP_Y, LINE_H, LEFT_X = 800, 16, 50

# A page is a list of lines; "" is an empty gap (no text drawn at that line).
Page = Sequence[str]


@dataclass
class OutlineItem:
    title: str
    page: int  # 0-based
    children: list["OutlineItem"] = field(default_factory=list)


def refs(nums: Sequence[int]) -> str:
    return " ".join(f"{n} 0 R" for n in nums)


def _pdf_string_hex(cids: Sequence[int]) -> bytes:
    return b"<" + "".join(f"{c:04X}" for c in cids).encode() + b">"


def _to_unicode_cmap(chars: Sequence[str]) -> bytes:
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Kioku-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    for start in range(0, len(chars), 100):
        part = chars[start : start + 100]
        lines.append(f"{len(part)} beginbfchar")
        for i, ch in enumerate(part, start=start + 1):
            utf16 = ch.encode("utf-16-be").hex().upper()
            lines.append(f"<{i:04X}> <{utf16}>")
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(lines).encode()


class _Objects:
    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    def reserve(self) -> int:
        self.bodies.append(b"")
        return len(self.bodies)

    def set(self, num: int, body: bytes) -> None:
        self.bodies[num - 1] = body

    def add(self, body: bytes) -> int:
        num = self.reserve()
        self.set(num, body)
        return num

    def stream(self, data: bytes, extra: bytes = b"", compress: bool = True) -> int:
        if compress:
            data = zlib.compress(data)
            extra += b" /Filter /FlateDecode"
        head = b"<< /Length " + str(len(data)).encode() + extra + b" >>\nstream\n"
        return self.add(head + data + b"\nendstream")

    def serialize(self, root: int, info: int | None = None) -> bytes:
        out = io.BytesIO()
        out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for num, body in enumerate(self.bodies, start=1):
            offsets.append(out.tell())
            out.write(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")
        xref = out.tell()
        out.write(f"xref\n0 {len(self.bodies) + 1}\n0000000000 65535 f \n".encode())
        for off in offsets:
            out.write(f"{off:010d} 00000 n \n".encode())
        trailer = f"trailer\n<< /Size {len(self.bodies) + 1} /Root {root} 0 R"
        if info is not None:
            trailer += f" /Info {info} 0 R"
        out.write(f"{trailer} >>\nstartxref\n{xref}\n%%EOF\n".encode())
        return out.getvalue()


def raw_pdf(
    pages: Sequence[Page],
    *,
    lang: str | None = None,
    compress: bool = True,
    cover_jpeg: tuple[bytes, int, int] | None = None,
    to_unicode: bool = True,
) -> bytes:
    """A PDF whose pages draw ``pages`` line by line (top to bottom)."""
    text = "".join("".join(page) for page in pages)
    chars = sorted({ch for ch in unicodedata.normalize("NFC", text)})
    cid = {ch: i for i, ch in enumerate(chars, start=1)}
    objs = _Objects()
    catalog = objs.reserve()
    pages_obj = objs.reserve()
    cmap = objs.stream(_to_unicode_cmap(chars)) if to_unicode else None
    descriptor = objs.add(
        b"<< /Type /FontDescriptor /FontName /KiokuSans /Flags 32 /FontBBox [0 -200 1000 900]"
        b" /ItalicAngle 0 /Ascent 900 /Descent -200 /CapHeight 700 /StemV 80 >>"
    )
    cid_font = objs.add(
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /KiokuSans"
        b" /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >>"
        b" /FontDescriptor " + f"{descriptor} 0 R".encode() + b" /DW 500 >>"
    )
    font = objs.add(
        b"<< /Type /Font /Subtype /Type0 /BaseFont /KiokuSans /Encoding /Identity-H"
        b" /DescendantFonts ["
        + f"{cid_font} 0 R".encode()
        + b"]"
        + (f" /ToUnicode {cmap} 0 R".encode() if cmap else b"")
        + b" >>"
    )
    image = None
    if cover_jpeg is not None:
        data, w, h = cover_jpeg
        image = objs.stream(
            data,
            f" /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB"
            " /BitsPerComponent 8 /Filter /DCTDecode".encode(),
            compress=False,
        )
    kids: list[int] = []
    for index, page in enumerate(pages):
        ops = [b"BT /F1 12 Tf"]
        for row, line in enumerate(page):
            if not line:
                continue
            y = TOP_Y - row * LINE_H
            codes = [cid[ch] for ch in unicodedata.normalize("NFC", line)]
            ops.append(f"1 0 0 1 {LEFT_X} {y} Tm ".encode() + _pdf_string_hex(codes) + b" Tj")
        ops.append(b"ET")
        resources = b"/Font << /F1 " + f"{font} 0 R".encode() + b" >>"
        if image is not None and index == 0:
            ops.append(f"q {PAGE_W} 0 0 {PAGE_H} 0 0 cm /Im1 Do Q".encode())
            resources += b" /XObject << /Im1 " + f"{image} 0 R".encode() + b" >>"
        content = objs.stream(b"\n".join(ops), compress=compress)
        kids.append(
            objs.add(
                f"<< /Type /Page /Parent {pages_obj} 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}]"
                f" /Contents {content} 0 R /Resources << ".encode()
                + resources
                + b" >> >>"
            )
        )
    objs.set(
        pages_obj,
        f"<< /Type /Pages /Count {len(kids)} /Kids [{refs(kids)}] >>".encode(),
    )
    lang_entry = f" /Lang ({lang})" if lang else ""
    objs.set(catalog, f"<< /Type /Catalog /Pages {pages_obj} 0 R{lang_entry} >>".encode())
    return objs.serialize(catalog)


def build_pdf(
    pages: Sequence[Page],
    *,
    info: dict[str, str] | None = None,
    outline: Sequence[OutlineItem] = (),
    lang: str | None = None,
    user_password: str | None = None,
    owner_password: str | None = None,
    cover_jpeg: tuple[bytes, int, int] | None = None,
    to_unicode: bool = True,
) -> bytes:
    data = raw_pdf(pages, lang=lang, cover_jpeg=cover_jpeg, to_unicode=to_unicode)
    if not (info or outline or user_password is not None or owner_password):
        return data
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    if info:
        writer.add_metadata(info)

    def add(items: Sequence[OutlineItem], parent: IndirectObject | None = None) -> None:
        for item in items:
            ref = writer.add_outline_item(title=item.title, page_number=item.page, parent=parent)
            add(item.children, ref)

    add(outline)
    if user_password is not None or owner_password:
        writer.encrypt(
            user_password=user_password or "",
            owner_password=owner_password,
            algorithm="AES-128",
        )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def jpeg(width: int = 600, height: int = 900) -> tuple[bytes, int, int]:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, "JPEG")
    return out.getvalue(), width, height


# ---- sample content ---------------------------------------------------------------------------

LOREM_VI = (
    "Năm ấy, ông Earnshaw đi Liverpool và hứa sẽ mang quà về cho các con. Đường xa, trời "
    "mưa tầm tã, nhưng ông vẫn giữ lời hứa của mình với từng đứa trẻ trong nhà."
)


def prose_lines(sentences: int, width: int = 70, seed: str = LOREM_VI) -> list[str]:
    """Hard-wrapped lines (``width`` chars) of ``sentences`` copies of ``seed``; the last line of
    the paragraph is short."""
    words = " ".join([seed] * sentences).split()
    lines: list[str] = []
    current = ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    if current:
        lines.append(current)
    return lines


def cp1258_bytes(text: str) -> bytes:
    """Encode Vietnamese as windows-1258 (base letters precomposed, tones as combining marks)."""
    tones = "\u0300\u0301\u0303\u0309\u0323"
    out = bytearray()
    for ch in text:
        try:
            out += ch.encode("cp1258")
            continue
        except UnicodeEncodeError:
            pass
        parts = unicodedata.normalize("NFD", ch)
        base = unicodedata.normalize("NFC", "".join(c for c in parts if c not in tones))
        out += base.encode("cp1258") + "".join(c for c in parts if c in tones).encode("cp1258")
    return bytes(out)
