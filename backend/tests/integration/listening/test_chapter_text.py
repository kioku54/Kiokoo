"""``/chapters/{id}/text``: display text by segment for read-along."""

import uuid

import httpx
import pytest

from app.core.db import session_scope
from app.models import Segment, SegmentKind
from tests.factories import make_book

from .conftest import SM, assert_error

pytestmark = pytest.mark.integration


async def test_chapter_text(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker, chapters=[()], with_render=False)
    chapter_id = refs.chapter_ids[0]
    K = SegmentKind
    rows = [
        (-1, K.INTRO, "Sách thử, Tác giả"),
        (0, K.HEADING, "Chương một"),
        (1, K.BODY, "Một câu rất dài được cắt làm hai phần."),
        (1, K.BODY, ""),  # continuation piece of the previous sentence
        (2, K.BODY, "Đoạn sau."),
    ]
    async with session_scope(db_sessionmaker) as s:
        s.add_all(
            Segment(
                chapter_id=chapter_id,
                idx=i,
                para_idx=para,
                kind=kind,
                text_display=text,
                text_tts=text or "phần hai",
                text_hash=f"h{i}",
                pause_after_ms=0,
            )
            for i, (para, kind, text) in enumerate(rows)
        )

    resp = await client.get(f"/chapters/{chapter_id}/text", headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "chapter_id": str(chapter_id),
        "book_id": str(refs.book_id),
        "idx": 0,
        "title": "c0",
        "segments": [
            {"idx": 0, "para": -1, "kind": "intro", "text": "Sách thử, Tác giả"},
            {"idx": 1, "para": 0, "kind": "heading", "text": "Chương một"},
            {"idx": 2, "para": 1, "kind": "body", "text": "Một câu rất dài được cắt làm hai phần."},
            {"idx": 4, "para": 2, "kind": "body", "text": "Đoạn sau."},
        ],
    }

    assert_error(await client.get(f"/chapters/{uuid.uuid4()}/text", headers=auth), 404, "not_found")
