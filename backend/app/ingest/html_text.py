"""(X)HTML → ordered text blocks, preserving paragraph boundaries.

Headings become `heading` blocks; every other block-level element (`<p>`, `<li>`, `<blockquote>`,
`<div>` text, …) becomes a `paragraph` block. `<br>` also ends a block (verse, badly marked-up
prose). Images, scripts, styles, hidden content, footnote reference markers and verse line /
printed page numbers (a purely numeric inline element marked as such or floated out of the
text flow, e.g. Wikisource poems) are dropped.

While walking a document the extractor also records the block offset of requested anchor ids,
so a chapter can start in the middle of a file (several chapters per file separated by anchors).
"""

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.entities import name2codepoint

from bs4 import BeautifulSoup, Tag
from bs4.element import (
    CData,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    PageElement,
    ProcessingInstruction,
)
from lxml import etree

from app.ingest.limits import check_markup
from app.ingest.model import Block, BlockKind

HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
BLOCK_TAGS = HEADING_TAGS | frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "caption",
        "center",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hgroup",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
SKIP_TAGS = frozenset(
    {
        "audio",
        "button",
        "canvas",
        "embed",
        "head",
        "iframe",
        "img",
        "image",
        "input",
        "map",
        "math",
        "noscript",
        "object",
        "picture",
        "rp",
        "rt",
        "script",
        "select",
        "source",
        "style",
        "svg",
        "template",
        "textarea",
        "title",
        "track",
        "video",
    }
)
_NOTE_BODY_TYPES = frozenset({"footnote", "endnote", "rearnote", "note"})
# Note references and the "back to text" links of note bodies (``↩``, Wikisource ``↑``).
_NOTEREF_TYPES = frozenset({"noteref", "doc-noteref", "backlink", "doc-backlink"})

_WS_RE = re.compile(r"\s+")
# Soft hyphen, zero-width characters, BOM, invisible bidi controls (LRM/RLM, embeddings,
# isolates) and C0/DEL control characters (Postgres text cannot store NUL; the others are
# meaningless for speech).
_INVISIBLE_RE = re.compile(
    "[\u00ad\u200b\u200c\u200d\u2060\ufeff\u200e\u200f\u202a-\u202e\u2066-\u2069"
    "\x00-\x08\x0e-\x1f\x7f]"
)
# Text of a footnote reference link: "[1]", "(12)", "[*]", "1", "*", "†", "[a]".
_NOTE_LINK_RE = re.compile(
    r"^[\[\(\{]\s*[\w*†‡§]{1,4}\s*[\]\)\}]$|^[\d*†‡§]{1,4}$|^(?:[↑↩⤴^][\ufe0e\ufe0f]?){1,3}$"
)
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
# Verse line numbers and printed page numbers: a short, purely numeric inline element that is
# marked as such (class, epub:type, an id like "dong25"/"line25" naming its own number) or is
# taken out of the text flow by CSS (Wikisource poems float them into the margin).
_MARKER_TAGS = frozenset({"span", "small", "a", "b", "i", "em", "font", "sub", "sup"})
_MARKER_TEXT_RE = re.compile(r"^[0-9]{1,6}$")
_MARKER_CLASSES = frozenset(
    {"linenum", "linenumber", "line-number", "lineno", "pagenum", "pageno", "page-number"}
)
_PAGEBREAK_TYPES = frozenset({"pagebreak", "doc-pagebreak"})
_LINE_ID_RE = re.compile(r"^(?:dong|dòng|line|ln)[-_.]?([0-9]{1,6})$", re.IGNORECASE)
_OUT_OF_FLOW_STYLE_RE = re.compile(
    r"position\s*:\s*(?:absolute|fixed)|float\s*:\s*(?:left|right)", re.IGNORECASE
)
_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")
_XML_ENTITIES = frozenset({b"amp", b"lt", b"gt", b"quot", b"apos"})
_STRICT_XML = etree.XMLParser(
    recover=False, resolve_entities=False, no_network=True, load_dtd=False
)


def normalize_text(text: str) -> str:
    """NFC, drop invisible characters, collapse whitespace (incl. NBSP) and strip."""
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE_RE.sub("", text)
    return _WS_RE.sub(" ", text).strip()


def parse_html(data: bytes | str) -> BeautifulSoup:
    """Parse an (X)HTML document.

    Well-formed XHTML (the EPUB norm) is parsed as XML so self-closing anchors such as
    `<a id="c2"/>` stay empty; otherwise fall back to the lenient HTML parser.
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    check_markup(raw)
    if not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raw = _ENTITY_RE.sub(_numeric_entity, raw)
    try:
        etree.fromstring(raw, parser=_STRICT_XML)
    except (etree.XMLSyntaxError, ValueError):
        return BeautifulSoup(raw, "lxml")
    return BeautifulSoup(raw, "lxml-xml")


def _numeric_entity(match: re.Match[bytes]) -> bytes:
    """XHTML files often use HTML named entities (&nbsp;) that XML does not know."""
    name = match.group(1)
    if name in _XML_ENTITIES:
        return match.group(0)
    codepoint = name2codepoint.get(name.decode("ascii"))
    if codepoint is None:
        return match.group(0)
    return b"&#%d;" % codepoint


@dataclass
class ExtractedDocument:
    blocks: list[Block] = field(default_factory=list)
    anchors: dict[str, int] = field(default_factory=dict)  # id → index of the next block
    title: str | None = None  # <title> of the document


def extract_document(
    soup: BeautifulSoup, anchor_ids: frozenset[str] | set[str] = frozenset()
) -> ExtractedDocument:
    """Extract blocks from a parsed document, recording the block offset of `anchor_ids`."""
    extractor = _Extractor(frozenset(anchor_ids))
    root = soup.find("body") or soup
    extractor.walk(root)
    extractor.flush()
    doc = ExtractedDocument(blocks=extractor.blocks, anchors=extractor.anchors)
    title_tag = soup.find("title")
    if title_tag is not None:
        doc.title = normalize_text(title_tag.get_text()) or None
    return doc


def html_to_blocks(html: bytes | str) -> list[Block]:
    """Convenience: parse and extract all blocks of a document or fragment."""
    return extract_document(parse_html(html)).blocks


def html_to_plain_text(html: str) -> str:
    """Strip HTML (e.g. `dc:description`), keeping paragraphs separated by blank lines."""
    if "<" not in html:
        return normalize_text(html)
    check_markup(html.encode("utf-8"))
    soup = BeautifulSoup(html, "lxml")
    blocks = extract_document(soup).blocks
    return "\n\n".join(block.text for block in blocks)


class _Extractor:
    def __init__(self, anchor_ids: frozenset[str]) -> None:
        self.anchor_ids = anchor_ids
        self.blocks: list[Block] = []
        self.anchors: dict[str, int] = {}
        self._buffer: list[str] = []
        self._buffer_kind: BlockKind | None = None
        self._heading_depth = 0

    def flush(self) -> None:
        if self._buffer_kind is not None:
            text = normalize_text("".join(self._buffer))
            if text:
                self.blocks.append(Block(kind=self._buffer_kind, text=text))
        self._buffer = []
        self._buffer_kind = None

    def add_text(self, text: str) -> None:
        if self._buffer_kind is None:
            if not text.strip():
                return
            self._buffer_kind = "heading" if self._heading_depth else "paragraph"
        self._buffer.append(text)

    def mark(self, anchor_id: str) -> None:
        if anchor_id in self.anchors:
            return
        # An anchor inside a paragraph splits it: text before belongs to the previous chapter.
        self.flush()
        self.anchors[anchor_id] = len(self.blocks)

    def walk(self, node: Tag) -> None:
        """Depth-first walk with an explicit stack: deeply nested markup (a hostile EPUB can
        nest thousands of elements) must not hit Python's recursion limit."""
        stack: list[tuple[Iterator[PageElement], tuple[bool, bool] | None]] = [
            (iter(node.children), None)
        ]
        while stack:
            children, opened = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                if opened is not None:
                    self._leave(*opened)
                continue
            if isinstance(child, Tag):
                entered = self._enter(child)
                if entered is not None:
                    stack.append((iter(child.children), entered))
            elif isinstance(child, NavigableString):
                if isinstance(child, (Comment, Declaration, Doctype, ProcessingInstruction)):
                    continue
                if isinstance(child, CData):
                    continue
                self.add_text(str(child))

    def _enter(self, tag: Tag) -> tuple[bool, bool] | None:
        """Start of an element. Returns (is_heading, is_block) when its children must be
        walked, None when the element is skipped or empty by nature (``<br>``)."""
        name = (tag.name or "").lower().split(":")[-1]
        if (
            name in SKIP_TAGS
            or _is_hidden(tag)
            or _is_note_body(tag)
            or _is_note_ref(tag)
            or _is_number_marker(tag, name)
        ):
            self._mark_skipped(tag)
            return None
        is_block = name in BLOCK_TAGS
        if is_block:
            self.flush()
        self._mark_tag(tag, name)
        if name == "br":
            self.flush()
            return None
        is_heading = name in HEADING_TAGS
        if is_heading:
            self._heading_depth += 1
        return is_heading, is_block

    def _leave(self, is_heading: bool, is_block: bool) -> None:
        if is_heading:
            self._heading_depth -= 1
        if is_block:
            self.flush()

    def _mark_tag(self, tag: Tag, name: str) -> None:
        if not self.anchor_ids:
            return
        for key in ("id", "xml:id") + (("name",) if name == "a" else ()):
            value = tag.get(key)
            if isinstance(value, str) and value in self.anchor_ids:
                self.mark(value)

    def _mark_skipped(self, tag: Tag) -> None:
        """Anchors inside dropped content (e.g. an id on an image) still mark a position."""
        if not self.anchor_ids:
            return
        for el in (tag, *tag.find_all(True)):
            name = (el.name or "").lower().split(":")[-1]
            self._mark_tag(el, name)


def _epub_types(tag: Tag) -> set[str]:
    values: set[str] = set()
    for key in ("epub:type", "role"):
        raw = tag.get(key)
        if isinstance(raw, list):
            raw = " ".join(raw)
        if isinstance(raw, str):
            values.update(raw.lower().split())
    return values


def _is_hidden(tag: Tag) -> bool:
    if tag.has_attr("hidden"):
        return True
    style = tag.get("style")
    return isinstance(style, str) and bool(_HIDDEN_STYLE_RE.search(style))


def _is_note_body(tag: Tag) -> bool:
    """Pop-up footnotes (`<aside epub:type="footnote">`) are not read inline."""
    if (tag.name or "").lower().split(":")[-1] != "aside":
        return False
    types = _epub_types(tag)
    return bool(types & _NOTE_BODY_TYPES) or "doc-footnote" in types or "doc-endnote" in types


def _is_number_marker(tag: Tag, name: str) -> bool:
    """Verse line number or printed page number (not part of the text to read)."""
    if name not in _MARKER_TAGS:
        return False
    # Attributes first (cheap), then the text of a few nodes at most: calling get_text() on
    # every inline element is quadratic on deeply nested markup (hostile EPUBs).
    classes = tag.get("class")
    tokens = classes if isinstance(classes, list) else str(classes or "").split()
    style = tag.get("style")
    tag_id = tag.get("id")
    id_match = _LINE_ID_RE.match(tag_id) if isinstance(tag_id, str) else None
    marked = (
        bool(_epub_types(tag) & _PAGEBREAK_TYPES)
        or bool({token.lower() for token in tokens} & _MARKER_CLASSES)
        or (isinstance(style, str) and _OUT_OF_FLOW_STYLE_RE.search(style) is not None)
        or id_match is not None
    )
    if not marked:
        return False
    text = _short_text(tag)
    if text is None or not _MARKER_TEXT_RE.match(text):
        return False
    return id_match is None or int(id_match.group(1)) == int(text)


_MARKER_MAX_NODES = 8


def _short_text(tag: Tag) -> str | None:
    """Normalized text of ``tag`` if it spans at most a few nodes, else ``None``."""
    parts: list[str] = []
    for count, node in enumerate(tag.descendants):
        if count >= _MARKER_MAX_NODES:
            return None
        if type(node) is NavigableString:  # text only, not comments/CDATA
            parts.append(str(node))
    return normalize_text("".join(parts))


def _is_note_ref(tag: Tag) -> bool:
    if _epub_types(tag) & _NOTEREF_TYPES:
        return True
    name = (tag.name or "").lower().split(":")[-1]
    if name == "sup":
        text = normalize_text(tag.get_text())
        return bool(text) and not any(ch.isalpha() for ch in text)
    if name == "a" and tag.get("href"):
        text = normalize_text(tag.get_text())
        return bool(_NOTE_LINK_RE.match(text))
    return False
