"""EPUB metadata extraction (architecture Part I §3.1)."""

import io
import re
from pathlib import PurePosixPath

from bs4 import Tag
from lxml import etree
from PIL import Image, ImageOps, UnidentifiedImageError

from app.ingest.html_text import html_to_plain_text, normalize_text, parse_html
from app.ingest.limits import COVER_MAX_PIXELS
from app.ingest.model import BookMetadata, Cover
from app.ingest.package import (
    EpubPackage,
    ManifestItem,
    element_text,
    get_attr,
    iter_local,
    resolve_href,
)

COVER_MAX_SIDE = 1200
COVER_JPEG_QUALITY = 85
# Image formats accepted for covers (EPUB core media types plus WebP). Pillow would otherwise
# try every decoder it ships (TIFF, PSD, ICNS, ...), each one extra attack surface.
COVER_FORMATS = ("JPEG", "PNG", "GIF", "WEBP")
UNTITLED = "Untitled"

_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")
_ISBN_PREFIX_RE = re.compile(r"^(?:urn:)?isbn[:\s]*", re.IGNORECASE)


def extract_metadata(package: EpubPackage, *, filename: str | None = None) -> BookMetadata:
    meta = package.metadata_element()
    if meta is None:
        meta = etree.Element("metadata")
    refines = _refines(meta)
    series, series_index = _series(meta, refines)
    return BookMetadata(
        title=_title(meta, refines) or _filename_title(filename) or UNTITLED,
        authors=_authors(meta, refines),
        language=_language(meta),
        description=_description(meta),
        publisher=_first_text(meta, "publisher"),
        published_year=_year(meta),
        isbn=_isbn(meta),
        series=series,
        series_index=series_index,
        tags=_tags(meta),
        cover=_cover(package, meta),
    )


# -- helpers -------------------------------------------------------------------------------


def _dc(meta: etree._Element, name: str) -> list[etree._Element]:
    return [el for el in iter_local(meta, name) if el is not meta]


def _first_text(meta: etree._Element, name: str) -> str | None:
    for el in _dc(meta, name):
        text = normalize_text(element_text(el))
        if text:
            return text
    return None


def _refines(meta: etree._Element) -> dict[str, dict[str, str]]:
    """EPUB 3 `<meta refines="#id" property="…">value</meta>` → {id: {property: value}}."""
    result: dict[str, dict[str, str]] = {}
    for el in iter_local(meta, "meta"):
        target = el.get("refines")
        prop = el.get("property")
        if target and prop and target.startswith("#"):
            props = result.setdefault(target[1:], {})
            props.setdefault(prop.strip(), normalize_text(element_text(el)))
    return result


def _named_meta(meta: etree._Element, name: str) -> str | None:
    """EPUB 2 / calibre `<meta name="…" content="…"/>`."""
    for el in iter_local(meta, "meta"):
        if (el.get("name") or "").strip() == name:
            value = normalize_text(el.get("content") or "")
            if value:
                return value
    return None


def _title(meta: etree._Element, refines: dict[str, dict[str, str]]) -> str | None:
    titles = [(el, normalize_text(element_text(el))) for el in _dc(meta, "title")]
    titles = [(el, text) for el, text in titles if text]
    for el, text in titles:
        if refines.get(el.get("id") or "", {}).get("title-type") == "main":
            return text
    return titles[0][1] if titles else None


def _filename_title(filename: str | None) -> str | None:
    if not filename:
        return None
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    return normalize_text(stem.replace("_", " ")) or None


def _authors(meta: etree._Element, refines: dict[str, dict[str, str]]) -> tuple[str, ...]:
    all_names: list[str] = []
    authors: list[str] = []
    for el in _dc(meta, "creator"):
        name = normalize_text(element_text(el))
        if not name or name in all_names:
            continue
        all_names.append(name)
        role = get_attr(el, "role") or refines.get(el.get("id") or "", {}).get("role")
        if role is None or role.strip().lower() == "aut":
            authors.append(name)
    return tuple(authors or all_names)


def _language(meta: etree._Element) -> str | None:
    language = _first_text(meta, "language")
    if language is None or language.lower() in {"und", "unknown", "zxx"}:
        return None
    return language


def _description(meta: etree._Element) -> str | None:
    for el in _dc(meta, "description"):
        raw = element_text(el)
        if raw:
            return html_to_plain_text(raw) or None
    return None


def _year(meta: etree._Element) -> int | None:
    dated: list[tuple[int, str]] = []
    for el in _dc(meta, "date"):
        event = (get_attr(el, "event") or "").strip().lower()
        if event in {"modification", "creation"}:
            rank = 2
        elif event in {"", "publication", "original-publication"}:
            rank = 0 if event else 1
        else:
            rank = 2
        dated.append((rank, element_text(el)))
    for _, text in sorted(dated, key=lambda pair: pair[0]):
        match = _YEAR_RE.search(text)
        if match and 1000 <= int(match.group(1)) <= 2999:
            return int(match.group(1))
    return None


def _isbn(meta: etree._Element) -> str | None:
    loose: str | None = None
    for el in _dc(meta, "identifier"):
        raw = element_text(el)
        scheme = (get_attr(el, "scheme") or "").strip().lower()
        candidate = re.sub(r"[\s\-]", "", _ISBN_PREFIX_RE.sub("", raw)).upper()
        if _valid_isbn(candidate):
            return candidate
        # With an explicit ISBN scheme, accept a well-formed number even if the checksum fails.
        is_isbn = scheme == "isbn" or raw.lower().startswith(("urn:isbn:", "isbn"))
        if loose is None and is_isbn and re.fullmatch(r"\d{13}|\d{9}[\dX]", candidate):
            loose = candidate
    return loose


def _valid_isbn(value: str) -> bool:
    if re.fullmatch(r"97[89]\d{10}", value):
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(value[:12]))
        return (10 - total % 10) % 10 == int(value[12])
    if re.fullmatch(r"\d{9}[\dX]", value):
        total = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(value))
        return total % 11 == 0
    return False


def _series(
    meta: etree._Element, refines: dict[str, dict[str, str]]
) -> tuple[str | None, float | None]:
    name = _named_meta(meta, "calibre:series")
    index_raw = _named_meta(meta, "calibre:series_index")
    if name is None:
        for el in iter_local(meta, "meta"):
            if (el.get("property") or "").strip() != "belongs-to-collection":
                continue
            value = normalize_text(element_text(el))
            props = refines.get(el.get("id") or "", {})
            if not value or props.get("collection-type", "series") != "series":
                continue
            name, index_raw = value, props.get("group-position")
            break
    if name is None:
        return None, None
    index: float | None = None
    if index_raw:
        try:
            index = float(index_raw.replace(",", "."))
        except ValueError:
            index = None
    return name, index


def _tags(meta: etree._Element) -> tuple[str, ...]:
    tags: list[str] = []
    seen: set[str] = set()
    for el in _dc(meta, "subject"):
        for part in element_text(el).split(";"):
            tag = normalize_text(part)
            if tag and tag.casefold() not in seen:
                seen.add(tag.casefold())
                tags.append(tag)
    return tuple(tags)


# -- cover ---------------------------------------------------------------------------------


def _cover(package: EpubPackage, meta: etree._Element) -> Cover | None:
    for path in _cover_candidates(package, meta):
        data = package.read(path)
        if data:
            cover = process_cover(data)
            if cover is not None:
                return cover
    return None


def _cover_candidates(package: EpubPackage, meta: etree._Element) -> list[str]:
    images = [item for item in package.manifest.values() if item.media_type.startswith("image/")]
    candidates: list[str] = []

    def add(path: str | None) -> None:
        if path and path not in candidates:
            candidates.append(path)

    # 1. EPUB 3: manifest item with properties="cover-image".
    for item in images:
        if "cover-image" in item.properties:
            add(item.path)
    # 2. EPUB 2: <meta name="cover" content="manifest-id"> (sometimes an href instead of an id).
    cover_ref = _named_meta(meta, "cover")
    if cover_ref:
        item = package.manifest.get(cover_ref)
        if item is not None:
            add(
                item.path if item.media_type.startswith("image/") else _image_in_page(package, item)
            )
        else:
            resolved = resolve_href(package.opf_path, cover_ref)
            if resolved is not None and package.exists(resolved[0]):
                add(resolved[0])
    # 3. EPUB 2 guide: <reference type="cover" href="cover.xhtml"/>.
    for ref_type, href in package.guide_references():
        if ref_type not in {"cover", "cover-image"}:
            continue
        resolved = resolve_href(package.opf_path, href)
        if resolved is None:
            continue
        item = package.by_path.get(package.zip_name(resolved[0]) or resolved[0])
        if item is not None and item.media_type.startswith("image/"):
            add(item.path)
        elif item is not None:
            add(_image_in_page(package, item))
    # 4. Heuristic: an image whose id or file name mentions "cover".
    for item in images:
        if "cover" in item.id.lower() or "cover" in PurePosixPath(item.path).name.lower():
            add(item.path)
    return candidates


def _image_in_page(package: EpubPackage, item: ManifestItem) -> str | None:
    """First image referenced by an XHTML cover page (`<img src>` or SVG `<image href>`)."""
    data = package.read(item.path)
    if not data:
        return None
    soup = parse_html(data)
    for tag in soup.find_all(["img", "image"]):
        if not isinstance(tag, Tag):
            continue
        href = tag.get("src") or tag.get("xlink:href") or tag.get("href")
        if isinstance(href, str):
            resolved = resolve_href(item.path, href)
            if resolved is not None and package.exists(resolved[0]):
                return package.zip_name(resolved[0])
    return None


def process_cover(data: bytes) -> Cover | None:
    """Re-encode a cover image as RGB JPEG with the longest side ≤ COVER_MAX_SIDE."""
    try:
        with Image.open(io.BytesIO(data), formats=COVER_FORMATS) as opened:
            opened.draft("RGB", (COVER_MAX_SIDE, COVER_MAX_SIDE))
            # Decompression bombs: Pillow only refuses above 2x MAX_IMAGE_PIXELS (~179 MP) and
            # merely warns below that; a 20 KB PNG can decode to ~170 MP (~700 MB as RGBA).
            # draft() has already shrunk large JPEGs, so this only rejects absurd images.
            width, height = opened.size
            if width * height > COVER_MAX_PIXELS:
                return None
            img = ImageOps.exif_transpose(opened)
            if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                img = Image.new("RGB", rgba.size, (255, 255, 255))
                img.paste(rgba, mask=rgba.getchannel("A"))
            else:
                img = img.convert("RGB")
            img.thumbnail((COVER_MAX_SIDE, COVER_MAX_SIDE), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, "JPEG", quality=COVER_JPEG_QUALITY, optimize=True)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return None
    return Cover(data=out.getvalue())
