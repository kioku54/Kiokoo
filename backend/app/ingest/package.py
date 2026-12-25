"""Low-level EPUB container access: zip, container.xml, OPF manifest and spine.

The zip and OPF are read directly with zipfile + lxml instead of ebooklib: ebooklib eagerly
reads every manifest entry and fails the whole book on a single missing file, while real-world
EPUBs are often slightly broken. Parsing here is tolerant (recovering XML parser, local-name
matching that ignores wrong namespaces) and safe (no entity expansion, no network).
"""

import io
import posixpath
import zipfile
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from lxml import etree

from app.ingest.errors import IngestError
from app.ingest.limits import MAX_TOTAL_READ_BYTES, check_markup

MAX_ENTRY_BYTES = 64 * 1024 * 1024  # guard against zip bombs
MAX_ARCHIVE_ENTRIES = 20_000

# Font obfuscation is not DRM: the text stays readable.
_FONT_OBFUSCATION_ALGORITHMS = frozenset(
    {
        "http://www.idpf.org/2008/embedding",
        "http://ns.adobe.com/pdf/enc#RC",
    }
)

_XML_PARSER = etree.XMLParser(
    recover=True, resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
)


def parse_xml(data: bytes) -> etree._Element | None:
    """Parse XML tolerantly and safely; None if nothing usable could be parsed.

    Raises IngestError for a document too large to parse safely."""
    check_markup(data)
    try:
        root = etree.fromstring(data, parser=_XML_PARSER)
    except (etree.XMLSyntaxError, ValueError):
        return None
    return root


def local_name(el: etree._Element) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].split(":")[-1]


def iter_local(root: etree._Element, name: str) -> list[etree._Element]:
    """All descendants (and root) with the given local name, in document order."""
    return [el for el in root.iter() if local_name(el) == name]


def child_local(el: etree._Element, name: str) -> list[etree._Element]:
    return [child for child in el if local_name(child) == name]


def get_attr(el: etree._Element, name: str) -> str | None:
    """Attribute lookup by local name, ignoring any namespace prefix."""
    value = el.get(name)
    if value is not None:
        return value
    for key, val in el.attrib.items():
        if str(key).rsplit("}", 1)[-1].split(":")[-1] == name:
            return str(val)
    return None


def element_text(el: etree._Element) -> str:
    return "".join(str(text) for text in el.itertext()).strip()


def resolve_href(base_path: str, href: str) -> tuple[str, str | None] | None:
    """Resolve an href found in `base_path` to (zip path, fragment); None for external links."""
    parts = urlsplit(href.strip())
    if parts.scheme or parts.netloc:
        return None
    fragment = unquote(parts.fragment) or None
    if not parts.path:
        return base_path, fragment
    joined = posixpath.join(posixpath.dirname(base_path), unquote(parts.path))
    path = posixpath.normpath(joined).lstrip("/")
    if path.startswith("../") or path == "..":
        return None
    return path, fragment


@dataclass(frozen=True)
class ManifestItem:
    id: str
    path: str  # full path inside the zip
    media_type: str
    properties: frozenset[str]


@dataclass(frozen=True)
class SpineItem:
    item: ManifestItem
    linear: bool


class EpubPackage:
    """An opened EPUB: zip access plus parsed OPF package document."""

    def __init__(self, zf: zipfile.ZipFile, opf_path: str, opf: etree._Element) -> None:
        self.zip = zf
        self.opf_path = opf_path
        self.opf_dir = posixpath.dirname(opf_path)
        self.opf = opf
        self._names = {name: name for name in zf.namelist()}
        self._names_lower = {name.lower(): name for name in zf.namelist()}
        self._bytes_read = 0  # decompressed bytes handed out by read(), repeats included
        self.version = (opf.get("version") or "2.0").strip()
        self.manifest: dict[str, ManifestItem] = {}
        self.by_path: dict[str, ManifestItem] = {}
        self._load_manifest()
        self.spine: list[SpineItem] = []
        self.spine_toc_id: str | None = None
        self._load_spine()

    # -- zip access -------------------------------------------------------------------------

    def zip_name(self, path: str) -> str | None:
        return self._names.get(path) or self._names_lower.get(path.lower())

    def exists(self, path: str) -> bool:
        return self.zip_name(path) is not None

    def read(self, path: str) -> bytes | None:
        name = self.zip_name(path)
        if name is None:
            return None
        info = self.zip.getinfo(name)
        if info.file_size > MAX_ENTRY_BYTES:
            raise IngestError(f"The EPUB contains a file that is too large: {name}")
        # Zip bombs and amplification (the spine or TOC naming one big file many times).
        # file_size is a hard cap: zipfile never returns more than the declared size.
        self._bytes_read += info.file_size
        if self._bytes_read > MAX_TOTAL_READ_BYTES:
            raise IngestError("The EPUB is too large once uncompressed.")
        try:
            return self.zip.read(name)
        except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
            raise IngestError(f"The EPUB file is damaged and cannot be read ({name}).") from exc

    def href_of(self, path: str, fragment: str | None = None) -> str:
        """Path relative to the OPF directory, as manifest hrefs are written."""
        rel = posixpath.relpath(path, self.opf_dir) if self.opf_dir else path
        return f"{rel}#{fragment}" if fragment else rel

    # -- OPF --------------------------------------------------------------------------------

    def metadata_element(self) -> etree._Element | None:
        found = iter_local(self.opf, "metadata")
        return found[0] if found else None

    def _load_manifest(self) -> None:
        for manifest in iter_local(self.opf, "manifest")[:1]:
            for el in child_local(manifest, "item"):
                item_id = el.get("id")
                href = el.get("href")
                if not item_id or not href:
                    continue
                resolved = resolve_href(self.opf_path, href)
                if resolved is None:
                    continue
                path = self.zip_name(resolved[0]) or resolved[0]
                media_type = (el.get("media-type") or "").strip().lower()
                if media_type == "image/jpg":
                    media_type = "image/jpeg"
                item = ManifestItem(
                    id=item_id,
                    path=path,
                    media_type=media_type,
                    properties=frozenset((el.get("properties") or "").split()),
                )
                self.manifest[item_id] = item
                self.by_path.setdefault(path, item)

    def _load_spine(self) -> None:
        for spine in iter_local(self.opf, "spine")[:1]:
            self.spine_toc_id = spine.get("toc")
            seen: set[str] = set()
            for ref in child_local(spine, "itemref"):
                item = self.manifest.get(ref.get("idref") or "")
                if item is None or not self.exists(item.path):
                    continue
                # A document listed twice would be read (and its text spoken) twice; a hostile
                # spine can repeat one large file thousands of times.
                if item.path in seen:
                    continue
                seen.add(item.path)
                linear = (ref.get("linear") or "yes").strip().lower() != "no"
                self.spine.append(SpineItem(item=item, linear=linear))

    def guide_references(self) -> list[tuple[str, str]]:
        """(type, href) pairs from the EPUB 2 `<guide>`."""
        refs: list[tuple[str, str]] = []
        for guide in iter_local(self.opf, "guide")[:1]:
            for ref in child_local(guide, "reference"):
                ref_type = (ref.get("type") or "").strip().lower()
                href = ref.get("href")
                if ref_type and href:
                    refs.append((ref_type, href))
        return refs


def open_package(data: bytes) -> EpubPackage:
    """Open an EPUB from bytes. Raises IngestError for invalid or DRM-protected files."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise IngestError("The file is not a valid EPUB (it is not a ZIP archive).") from exc
    names = zf.namelist()
    if len(names) > MAX_ARCHIVE_ENTRIES:
        raise IngestError("The EPUB contains too many files.")
    name_set = set(names)

    mimetype = _read_small(zf, "mimetype") if "mimetype" in name_set else None
    has_container = "META-INF/container.xml" in name_set
    if mimetype is not None and mimetype.strip() != b"application/epub+zip":
        raise IngestError("The file is a ZIP archive but not an EPUB.")
    if mimetype is None and not has_container:
        raise IngestError("The file is a ZIP archive but not an EPUB.")

    _check_drm(zf, name_set)

    opf_path = _find_opf_path(zf, name_set)
    if opf_path is None:
        raise IngestError("The EPUB is damaged: its package document (OPF) is missing.")
    opf_bytes = _read_small(zf, opf_path)
    opf = parse_xml(opf_bytes) if opf_bytes is not None else None
    if opf is None or local_name(opf) != "package":
        raise IngestError("The EPUB is damaged: its package document (OPF) cannot be read.")
    return EpubPackage(zf, opf_path, opf)


def _read_small(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
        if info.file_size > MAX_ENTRY_BYTES:
            return None
        return zf.read(info)
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        return None


def _find_opf_path(zf: zipfile.ZipFile, names: set[str]) -> str | None:
    container = _read_small(zf, "META-INF/container.xml")
    root = parse_xml(container) if container else None
    if root is not None:
        for rootfile in iter_local(root, "rootfile"):
            path = rootfile.get("full-path")
            media = rootfile.get("media-type") or "application/oebps-package+xml"
            if path and media == "application/oebps-package+xml":
                path = unquote(path).lstrip("/")
                if path in names:
                    return path
    candidates = sorted(name for name in names if name.lower().endswith(".opf"))
    return candidates[0] if len(candidates) == 1 else None


def _check_drm(zf: zipfile.ZipFile, names: set[str]) -> None:
    drm_message = "The EPUB is protected by DRM and cannot be read."
    if "META-INF/rights.xml" in names or "META-INF/sinf.xml" in names:
        raise IngestError(drm_message)
    if "META-INF/encryption.xml" not in names:
        return
    data = _read_small(zf, "META-INF/encryption.xml")
    root = parse_xml(data) if data else None
    if root is None:
        raise IngestError(drm_message)
    for method in iter_local(root, "EncryptionMethod"):
        if (method.get("Algorithm") or "") not in _FONT_OBFUSCATION_ALGORITHMS:
            raise IngestError(drm_message)
