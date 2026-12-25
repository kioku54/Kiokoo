from __future__ import annotations

import json
from uuid import UUID

from app.audio.anomaly import estimate_duration_ms, is_anomalous
from app.audio.concat import assemble_pcm
from app.audio.timings import build_timings, timings_json_bytes
from tests.unit.audio.helpers import SR, item

CHAPTER_ID = UUID("0b6f1f0e-4a8e-4d55-9a57-2b9f3c3c1d11")
KEY = "a" * 64


def _segments() -> list:
    return [
        item(0, para=-1, kind="intro", text="Chương 7", seconds=0.8, pause_ms=1000),
        item(1, para=0, kind="heading", text="Người lữ khách", seconds=1.2, pause_ms=800),
        item(2, para=1, text="Xem https://example.com/a/very/long/url", seconds=1.0, pause_ms=250),
        item(3, para=1, text="", seconds=1.0, pause_ms=250),  # continuation piece
        item(4, para=1, text="", seconds=0.5, pause_ms=600),  # continuation piece
        item(5, para=2, text="Buổi sáng hôm ấy trời trong và lạnh.", seconds=1.5, pause_ms=600),
    ]


def test_schema_matches_architecture() -> None:
    assembled = assemble_pcm(_segments(), sample_rate=SR)
    doc = build_timings(assembled.timings, chapter_id=CHAPTER_ID, chapter_key=KEY, duration_ms=9000)
    assert list(doc) == ["chapter_id", "chapter_key", "duration_ms", "segments"]
    assert doc["chapter_id"] == str(CHAPTER_ID) and doc["chapter_key"] == KEY
    assert doc["duration_ms"] == 9000
    for seg in doc["segments"]:
        assert list(seg) == ["idx", "para", "kind", "start_ms", "end_ms", "text"]
    intro = doc["segments"][0]
    assert (intro["idx"], intro["para"], intro["kind"], intro["start_ms"]) == (0, -1, "intro", 0)


def test_continuation_pieces_are_merged() -> None:
    assembled = assemble_pcm(_segments(), sample_rate=SR)
    doc = build_timings(
        assembled.timings, chapter_id=CHAPTER_ID, chapter_key=KEY, duration_ms=10**6
    )
    segs = doc["segments"]
    assert [s["idx"] for s in segs] == [0, 1, 2, 5]
    assert all(s["text"] for s in segs)
    merged = segs[2]
    raw = {t.idx: t for t in assembled.timings}
    assert merged["start_ms"] == raw[2].start_ms
    assert merged["end_ms"] == raw[4].end_ms
    assert segs[3]["start_ms"] - merged["end_ms"] == 600


def test_offset_shifts_and_clamps() -> None:
    assembled = assemble_pcm(_segments(), sample_rate=SR)
    last_end = assembled.timings[-1].end_ms
    doc = build_timings(
        assembled.timings,
        chapter_id=CHAPTER_ID,
        chapter_key=KEY,
        duration_ms=last_end + 10,
        offset_ms=30,
    )
    assert doc["segments"][0]["start_ms"] == 30
    assert doc["segments"][-1]["end_ms"] == last_end + 10


def test_json_bytes_keep_vietnamese() -> None:
    assembled = assemble_pcm(_segments(), sample_rate=SR)
    doc = build_timings(assembled.timings, chapter_id=CHAPTER_ID, chapter_key=KEY, duration_ms=1)
    raw = timings_json_bytes(doc)
    assert "Buổi sáng".encode() in raw
    assert json.loads(raw) == doc


def test_anomaly_bounds() -> None:
    assert not is_anomalous(7000, 100, 40, 150)
    assert is_anomalous(1000, 100, 40, 150)  # 10 ms/char: truncated
    assert is_anomalous(30_000, 100, 40, 150)  # 300 ms/char: repeats or long silence
    assert estimate_duration_ms(100) == 7000
