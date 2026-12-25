"""EPUB table of contents and chapter content extraction.

Rules (architecture Part I §3 stage 4, implementation plan G14/G15):

- Chapters are taken as-is from the TOC: each leaf entry is one chapter, parent entries only
  provide `group_title`. EPUB 3 `nav` is preferred over EPUB 2 `toc.ncx`.
- A chapter's content runs from its (file, #fragment) position to the next chapter's position,
  walking the spine in order, so several chapters may share one file and one chapter may span
  several files. Content before the first chapter (cover, title page…) is not part of any chapter.
- Content of a parent entry that precedes its first child (e.g. a "Phần I" title page) is
  prepended to that first child instead of being appended to the previous chapter.
- Spine items with `linear="no"` are only read when a TOC entry points into them.
- Without a usable TOC, every linear spine document with text is a chapter.
- TOC entries whose content has no text at all (e.g. a cover image page) are skipped.
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from bs4 import Tag
from lxml import etree

from app.ingest.errors import IngestError
from app.ingest.html_text import ExtractedDocument, extract_document, normalize_text, parse_html
from app.ingest.limits import MAX_BOOK_BLOCKS, MAX_BOOK_TEXT_CHARS
from app.ingest.metadata import extract_metadata
from app.ingest.model import Block, ParsedBook, ParsedChapter
from app.ingest.package import (
    EpubPackage,
    ManifestItem,
    child_local,
    element_text,
    get_attr,
    iter_local,
    open_package,
    parse_xml,
    resolve_href,
)

HTML_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html", "application/xml"})
NCX_MEDIA_TYPE = "application/x-dtbncx+xml"
MAX_TITLE_CHARS = 200

Target = tuple[str, str | None]  # (zip path, fragment)
Position = tuple[int, int]  # (document index in reading order, block offset)


@dataclass
class TocEntry:
    title: str
    target: Target | None
    children: list["TocEntry"] = field(default_factory=list)


@dataclass(frozen=True)
class _Leaf:
    title: str
    group_title: str | None
    target: Target
    lead_in: tuple[Target, ...]  # targets of parents whose first chapter is this leaf


@dataclass
class _Doc:
    item: ManifestItem
    linear: bool
    content: ExtractedDocument


def parse_epub(data: bytes, *, filename: str | None = None) -> ParsedBook:
    """Parse an EPUB into metadata and chapters. Raises IngestError for unusable books."""
    try:
        package = open_package(data)
        metadata = extract_metadata(package, filename=filename)
        chapters = extract_chapters(package)
    except RecursionError as exc:  # e.g. a TOC nested thousands of levels deep
        raise IngestError("The EPUB structure is too deeply nested to read.") from exc
    if not chapters:
        raise IngestError("The EPUB contains no readable text.")
    return ParsedBook(metadata=metadata, chapters=tuple(chapters))


def extract_chapters(package: EpubPackage) -> list[ParsedChapter]:
    toc = read_toc(package)
    if toc:
        chapters = _chapters_from_toc(package, toc)
        if chapters:
            return chapters
    return _chapters_from_spine(package)


# -- TOC -------------------------------------------------------------------------------------


def read_toc(package: EpubPackage) -> list[TocEntry]:
    """TOC from EPUB 3 nav if it has entries, else from EPUB 2 NCX; [] if neither is usable."""
    for reader in (_read_nav, _read_ncx):
        entries = reader(package)
        if _has_target(entries):
            return entries
    return []


def _has_target(entries: list[TocEntry]) -> bool:
    return any(entry.target is not None or _has_target(entry.children) for entry in entries)


def _nav_item(package: EpubPackage) -> ManifestItem | None:
    for item in package.manifest.values():
        if "nav" in item.properties:
            return item
    return None


def _read_nav(package: EpubPackage) -> list[TocEntry]:
    item = _nav_item(package)
    data = package.read(item.path) if item else None
    if item is None or data is None:
        return []
    soup = parse_html(data)
    navs = [nav for nav in soup.find_all("nav") if isinstance(nav, Tag)]
    toc_navs = [nav for nav in navs if "toc" in _attr_tokens(nav, "epub:type")]
    candidates = toc_navs or navs[:1]
    if not candidates:
        return []
    ol = candidates[0].find("ol")
    return _nav_list(ol, item.path) if isinstance(ol, Tag) else []


def _attr_tokens(tag: Tag, name: str) -> list[str]:
    raw = tag.get(name)
    if isinstance(raw, list):
        raw = " ".join(raw)
    return raw.lower().split() if isinstance(raw, str) else []


def _nav_list(ol: Tag, base_path: str) -> list[TocEntry]:
    entries: list[TocEntry] = []
    for li in ol.find_all("li", recursive=False):
        label: Tag | None = None
        sub: Tag | None = None
        for child in li.children:
            if not isinstance(child, Tag):
                continue
            if child.name == "ol" and sub is None:
                sub = child
            elif label is None and child.name in ("a", "span"):
                label = child
            elif label is None and child.name != "ol":
                found = child.find(["a", "span"])
                label = found if isinstance(found, Tag) else None
        title = ""
        target: Target | None = None
        if label is not None:
            title = normalize_text(label.get_text()) or normalize_text(str(label.get("title", "")))
            href = label.get("href") if label.name == "a" else None
            if isinstance(href, str) and href.strip():
                target = resolve_href(base_path, href)
        children = _nav_list(sub, base_path) if sub is not None else []
        if target is None and not children:
            continue
        entries.append(TocEntry(title=title, target=target, children=children))
    return entries


def _read_ncx(package: EpubPackage) -> list[TocEntry]:
    item = package.manifest.get(package.spine_toc_id or "")
    if item is None or item.media_type != NCX_MEDIA_TYPE:
        item = next((i for i in package.manifest.values() if i.media_type == NCX_MEDIA_TYPE), None)
    data = package.read(item.path) if item else None
    root = parse_xml(data) if data else None
    if item is None or root is None:
        return []
    nav_maps = iter_local(root, "navMap")
    return _ncx_points(nav_maps[0], item.path) if nav_maps else []


def _ncx_points(parent: etree._Element, base_path: str) -> list[TocEntry]:
    entries: list[TocEntry] = []
    for point in child_local(parent, "navPoint"):
        title = ""
        for label in child_local(point, "navLabel")[:1]:
            texts = child_local(label, "text")
            title = normalize_text(element_text(texts[0]) if texts else element_text(label))
        target: Target | None = None
        for content in child_local(point, "content")[:1]:
            src = get_attr(content, "src")
            if src and src.strip():
                target = resolve_href(base_path, src)
        children = _ncx_points(point, base_path)
        if target is None and not children:
            continue
        entries.append(TocEntry(title=title, target=target, children=children))
    return entries


def _flatten(
    entries: list[TocEntry], group: str | None, carry: list[Target], out: list[_Leaf]
) -> None:
    for entry in entries:
        if entry.children:
            if entry.target is not None:
                carry.append(entry.target)
            _flatten(entry.children, entry.title or group, carry, out)
        elif entry.target is not None:
            out.append(
                _Leaf(
                    title=entry.title,
                    group_title=group,
                    target=entry.target,
                    lead_in=tuple(carry),
                )
            )
            carry.clear()


# -- content ---------------------------------------------------------------------------------


def _is_html(item: ManifestItem) -> bool:
    return item.media_type in HTML_MEDIA_TYPES or item.path.lower().endswith(
        (".xhtml", ".html", ".htm")
    )


def _load_doc(
    package: EpubPackage, item: ManifestItem, anchors: set[str], skip: bool = False
) -> ExtractedDocument:
    if skip or not _is_html(item):
        return ExtractedDocument()
    data = package.read(item.path)
    if data is None:
        return ExtractedDocument()
    return extract_document(parse_html(data), anchors)


def _chapters_from_toc(package: EpubPackage, toc: list[TocEntry]) -> list[ParsedChapter]:
    leaves: list[_Leaf] = []
    _flatten(toc, None, [], leaves)

    # Reading order: the spine, then documents the TOC points to that are not in the spine.
    order: list[tuple[ManifestItem, bool]] = [(s.item, s.linear) for s in package.spine]
    known = {item.path for item, _ in order}
    for leaf in leaves:
        for path, _fragment in (leaf.target, *leaf.lead_in):
            name = package.zip_name(path)
            if name is None or name in known:
                continue
            item = package.by_path.get(name) or ManifestItem(
                id=name, path=name, media_type="", properties=frozenset()
            )
            order.append((item, False))
            known.add(name)

    anchors: dict[str, set[str]] = {}
    targeted: set[str] = set()
    for leaf in leaves:
        for path, fragment in (leaf.target, *leaf.lead_in):
            name = package.zip_name(path) or path
            targeted.add(name)
            if fragment:
                anchors.setdefault(name, set()).add(fragment)

    nav = _nav_item(package)
    docs = [
        _Doc(
            item=item,
            linear=linear,
            content=_load_doc(
                package,
                item,
                anchors.get(item.path, set()),
                skip=nav is not None and item.path == nav.path and item.path not in targeted,
            ),
        )
        for item, linear in order
    ]
    index = {doc.item.path: i for i, doc in enumerate(docs)}

    def position(target: Target) -> Position | None:
        path, fragment = target
        name = package.zip_name(path) or path
        doc_idx = index.get(name)
        if doc_idx is None:
            return None
        offset = docs[doc_idx].content.anchors.get(fragment, 0) if fragment else 0
        return doc_idx, offset

    located = [(leaf, pos) for leaf in leaves if (pos := position(leaf.target)) is not None]
    # Sorted copies + bisect keep this O(n log n): a hostile TOC can have 100k+ entries.
    raw_sorted = sorted(pos for _, pos in located)
    starts: list[Position] = []
    for leaf, pos in located:
        start = pos
        for lead in leaf.lead_in:
            lead_pos = position(lead)
            if lead_pos is None or lead_pos >= start:
                continue
            # Only claim the parent's content if no other chapter starts in between.
            i = bisect_left(raw_sorted, lead_pos)
            if i < len(raw_sorted) and raw_sorted[i] < pos:
                continue
            start = lead_pos
        starts.append(start)

    end_of_book: Position = (len(docs), 0)
    starts_sorted = sorted(set(starts))
    budget = _TextBudget()
    chapters: list[ParsedChapter] = []
    for (leaf, _pos), start in zip(located, starts, strict=True):
        i = bisect_right(starts_sorted, start)
        end = starts_sorted[i] if i < len(starts_sorted) else end_of_book
        blocks = _collect(docs, start, end)
        if not blocks:
            continue
        budget.spend(blocks)
        path, fragment = leaf.target
        chapters.append(
            ParsedChapter(
                idx=len(chapters),
                title=_clip(leaf.title) or f"Chương {len(chapters) + 1}",
                group_title=leaf.group_title or None,
                source_href=package.href_of(package.zip_name(path) or path, fragment),
                blocks=tuple(blocks),
            )
        )
    return chapters


def _collect(docs: list[_Doc], start: Position, end: Position) -> list[Block]:
    start_doc, start_offset = start
    end_doc, end_offset = end
    start_linear = docs[start_doc].linear
    blocks: list[Block] = []
    for k in range(start_doc, min(end_doc, len(docs) - 1) + 1):
        doc = docs[k]
        if k != start_doc:
            if not start_linear:
                break  # a chapter inside a linear="no" document ends with that document
            if not doc.linear:
                continue  # linear="no" documents not pointed to by the TOC are skipped
        lo = start_offset if k == start_doc else 0
        hi = end_offset if k == end_doc else len(doc.content.blocks)
        blocks.extend(doc.content.blocks[lo:hi])
    return blocks


def _chapters_from_spine(package: EpubPackage) -> list[ParsedChapter]:
    nav = _nav_item(package)
    budget = _TextBudget()
    docs: list[tuple[ManifestItem, ExtractedDocument]] = []
    for spine_item in package.spine:
        item = spine_item.item
        if not spine_item.linear or (nav is not None and item.path == nav.path):
            continue
        content = _load_doc(package, item, set())
        if content.blocks:
            budget.spend(content.blocks)
            docs.append((item, content))

    # A <title> repeated across documents is usually the book title, not a chapter title.
    title_counts: dict[str, int] = {}
    for _, content in docs:
        if content.title:
            title_counts[content.title] = title_counts.get(content.title, 0) + 1

    chapters: list[ParsedChapter] = []
    for item, content in docs:
        heading = next((b.text for b in content.blocks if b.kind == "heading"), None)
        doc_title = content.title if content.title and title_counts[content.title] == 1 else None
        title = _clip(heading or doc_title or "") or f"Chương {len(chapters) + 1}"
        chapters.append(
            ParsedChapter(
                idx=len(chapters),
                title=title,
                group_title=None,
                source_href=package.href_of(item.path),
                blocks=tuple(content.blocks),
            )
        )
    return chapters


class _TextBudget:
    """Total chapter text (characters and blocks) of a book. Several TOC entries pointing at
    the same position all get the same (shared) blocks, so a tiny EPUB could otherwise yield
    billions of characters or millions of paragraphs to segment and synthesize."""

    def __init__(self) -> None:
        self.chars = 0
        self.blocks = 0

    def spend(self, blocks: list[Block]) -> None:
        self.chars += sum(len(block.text) for block in blocks)
        self.blocks += len(blocks)
        if self.chars > MAX_BOOK_TEXT_CHARS or self.blocks > MAX_BOOK_BLOCKS:
            raise IngestError("The book is too long to process.")


def _clip(title: str) -> str:
    title = normalize_text(title)
    if len(title) <= MAX_TITLE_CHARS:
        return title
    return title[: MAX_TITLE_CHARS - 1].rstrip() + "…"
