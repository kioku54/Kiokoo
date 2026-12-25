import io
import json

from PIL import Image

from app.ingest import BookMetadata, parse_epub
from app.ingest.metadata import process_cover
from tests.fixtures import build_epubs as fx


def cover_size(meta: BookMetadata) -> tuple[int, int]:
    assert meta.cover is not None
    assert meta.cover.media_type == "image/jpeg"
    with Image.open(io.BytesIO(meta.cover.data)) as img:
        assert img.format == "JPEG"
        return img.size


def test_epub2_metadata_rich() -> None:
    meta = parse_epub(fx.epub2_metadata_rich()).metadata
    assert meta.to_extracted_json() == {
        "title": "Mùa hoa gạo",
        "authors": ["Nguyễn Văn An", "Trần Thị Bình"],  # translator (trl) excluded
        "language": "vi",
        "description": "Một câu chuyện cảm động về làng quê.\n\nĐoạn thứ hai.",
        "publisher": "Nhà xuất bản Mẫu",
        "published_year": 2019,  # publication event wins over modification
        "isbn": fx.ISBN13,  # uuid identifier skipped, hyphens removed
        "series": "Làng quê",
        "series_index": 2.0,
        "tags": ["Tiểu thuyết", "Lịch sử", "Văn học Việt Nam"],  # split on ";", deduplicated
        "has_cover": True,
    }
    assert cover_size(meta) == (1200, 900)  # 2000x1500 RGBA PNG → JPEG, longest side 1200


def test_epub3_metadata_with_refines() -> None:
    meta = parse_epub(fx.epub3_metadata_refines()).metadata
    assert meta.title == "Sông Hồng"  # title-type main wins over the first dc:title
    assert meta.authors == ("Phạm Minh Châu",)  # illustrator excluded
    assert meta.language == "vi-VN"
    assert meta.description == "Mô tả không có HTML."
    assert meta.isbn == fx.ISBN10
    assert meta.series == "Ký sự"
    assert meta.series_index == 1.5
    assert meta.published_year is None  # dcterms:modified is not a publication date
    assert meta.tags == ()
    assert cover_size(meta) == (800, 600)  # small covers are not upscaled


def test_guide_cover_and_filename_title_fallback() -> None:
    meta = parse_epub(fx.epub2_guide_cover_no_title(), filename="uploads/Sach_vi_du.epub").metadata
    assert meta.title == "Sach vi du"
    assert meta.isbn is None  # 13 digits but invalid checksum and no ISBN scheme
    assert meta.authors == ()
    assert cover_size(meta) == (800, 1200)


def test_title_fallback_without_filename() -> None:
    meta = parse_epub(fx.epub2_guide_cover_no_title()).metadata
    assert meta.title == "Untitled"


def test_simple_book_has_no_optional_metadata() -> None:
    meta = parse_epub(fx.epub2_ncx()).metadata
    assert meta.title == "Sách mẫu"
    assert meta.cover is None
    assert meta.isbn is None  # urn:uuid identifier
    assert meta.to_extracted_json()["has_cover"] is False


def test_to_extracted_json_is_json_serializable() -> None:
    for build in (fx.epub2_metadata_rich, fx.epub3_metadata_refines, fx.epub2_ncx):
        data = parse_epub(build()).metadata.to_extracted_json()
        assert "cover" not in data
        assert json.loads(json.dumps(data, ensure_ascii=False)) == data


def test_process_cover_rejects_garbage_and_resizes_palette_png() -> None:
    assert process_cover(b"not an image") is None
    img = Image.new("P", (3000, 600))
    buf = io.BytesIO()
    img.save(buf, "PNG", transparency=0)
    cover = process_cover(buf.getvalue())
    assert cover is not None
    with Image.open(io.BytesIO(cover.data)) as out:
        assert out.size == (1200, 240)
        assert out.mode == "RGB"
