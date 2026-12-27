"""The app's main journey, over HTTPS through Caddy: upload -> review -> confirm -> render ->
listen, then edits, a second voice and deletion (architecture Part II §3, diagrams 02-04).

The module renders one book once (``rendered``) and checks each contract on it; tests that
change shared state (lexicon, second render, delete) come last, in file order.
"""

import io
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from PIL import Image

from tests.system.harness import (
    Api,
    EpubBook,
    SseStream,
    chapter_ready_counts,
    confirm,
    error_code,
    expect,
    ingest,
    make_epub,
    object_gone,
    render_status,
    utcnow,
    wait_render_done,
    wait_until,
)

LEXICON_TERM = "Zorblax"  # only in chapter 2: a lexicon edit must re-render that chapter only


@dataclass
class Journey:
    epub: EpubBook
    book_id: str
    sse: SseStream
    render_id: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    processing_samples: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture(scope="module")
def stream(api: Api) -> Iterator[SseStream]:
    with SseStream(api) as s:
        yield s


@pytest.fixture(scope="module")
def journey(api: Api, stream: SseStream) -> Journey:
    epub = make_epub(
        "Hành trình hệ thống",
        chapters=4,
        paragraphs=3,
        sentences_per_paragraph=3,
        extra={1: f"Cuối cùng {LEXICON_TERM} đã về tới làng."},
    )
    detail = ingest(api, stream, epub)
    return Journey(epub=epub, book_id=detail["id"], sse=stream, detail=detail)


@pytest.fixture(scope="module")
def rendered(api: Api, journey: Journey, voice_id: str) -> Journey:
    mark = journey.sse.mark()
    journey.render_id = confirm(api, journey.book_id, voice_id)

    def done() -> bool:
        card = api.ok("GET", f"/processing/{journey.book_id}")
        journey.processing_samples.append(card)
        return card["stage"] == 7

    wait_until(done, timeout=180, interval=0.3, what="book rendered")
    journey.sse.wait_for(
        "book_done", after=mark, timeout=30, book_id=journey.book_id, render_id=journey.render_id
    )
    journey.detail = api.ok("GET", f"/books/{journey.book_id}")
    return journey


# --- stages 1-3 -----------------------------------------------------------------------------


def test_upload_review_and_duplicate(api: Api, journey: Journey) -> None:
    d = journey.detail
    assert d["status"] == "review"
    assert d["format"] == "epub"
    assert d["title"] == journey.epub.title
    assert d["authors"] == ["Tác Giả Thử"]
    assert d["size_bytes"] == len(journey.epub.data)
    assert d["metadata_extracted"]["title"] == journey.epub.title
    assert [c["title"] for c in d["chapters"]] == journey.epub.chapter_titles
    assert [c["idx"] for c in d["chapters"]] == list(range(len(journey.epub.chapter_titles)))
    assert all(c["status"] is None and c["char_count"] > 0 for c in d["chapters"])
    assert d["default_render_id"] is None and d["renders"] == []

    ready = journey.sse.of("book_ready_for_review", book_id=journey.book_id)
    assert len(ready) == 1 and ready[0].data["chapters"] == len(d["chapters"])

    # Stage 3: waiting for the user, highlighted, no ETA.
    card = next(b for b in api.ok("GET", "/processing")["books"] if b["book_id"] == journey.book_id)
    assert card["stage"] == 3
    assert card["status"] == "review"
    assert card["eta_done"] is None and card["eta_first_listen"] is None
    assert card["render_id"] is None

    # Same sha256 again: the existing book, nothing to upload.
    dup = api.post(
        "/books/init",
        json={
            "sha256": journey.epub.sha256,
            "filename": "again.epub",
            "size_bytes": len(journey.epub.data),
        },
    )
    expect(dup, 200)
    assert dup.json()["book"]["id"] == journey.book_id
    assert dup.json()["upload"] is None

    # Contract errors of init.
    bad = api.post("/books/init", json={"sha256": "0" * 64, "filename": "x.pdf", "size_bytes": 10})
    assert bad.status_code == 415
    huge = api.post(
        "/books/init",
        json={"sha256": "1" * 64, "filename": "x.epub", "size_bytes": 10 * 1024**3},
    )
    assert huge.status_code == 413


def test_patch_metadata_and_cover(api: Api, journey: Journey) -> None:
    patch = api.ok(
        "PATCH",
        f"/books/{journey.book_id}",
        json={
            "series": "Bộ thử nghiệm",
            "series_index": 2,
            "tags": ["thử", " hệ thống "],
            "description": "Sách dùng cho kiểm thử hệ thống.",
            "published_year": 2026,
        },
    )
    book = patch["book"]
    assert patch["resegment"] is None, "display-only fields must not resegment"
    assert book["series"] == "Bộ thử nghiệm" and book["series_index"] == 2
    assert book["tags"] == ["thử", "hệ thống"]
    assert book["metadata_extracted"]["title"] == journey.epub.title  # originals kept

    # The spoken title changes the intro: segments are recomputed (nothing rendered yet).
    patch = api.ok(
        "PATCH", f"/books/{journey.book_id}", json={"spoken_title": "Hành trình hệ thống mới"}
    )
    assert patch["resegment"] is not None
    assert patch["resegment"]["chapters_stale"] == 0

    bad = api.patch(f"/books/{journey.book_id}", json={"title": None})
    assert bad.status_code == 422

    # Cover: multipart upload, re-encoded as JPEG, served by a presigned media URL.
    img = Image.new("RGB", (1600, 900), (200, 80, 40))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    resp = api.put(
        f"/books/{journey.book_id}/cover",
        files={"file": ("cover.png", buf.getvalue(), "image/png")},
    )
    expect(resp, 200)
    cover_url = resp.json()["cover_url"]
    assert cover_url and cover_url.startswith("https://media.localhost/")
    got = api.http.get(cover_url)
    expect(got, 200)
    assert got.content[:2] == b"\xff\xd8", "cover is re-encoded as JPEG"
    assert max(Image.open(io.BytesIO(got.content)).size) <= 1200

    not_image = api.put(
        f"/books/{journey.book_id}/cover", files={"file": ("x.png", b"not an image", "image/png")}
    )
    assert not_image.status_code == 422


# --- stages 4-7 -----------------------------------------------------------------------------


def test_render_events_and_processing(api: Api, rendered: Journey) -> None:
    j = rendered
    chapters = j.detail["chapters"]
    assert j.detail["status"] == "ready"
    assert j.detail["default_render_id"] == j.render_id
    assert all(c["status"] == "done" and c["duration_ms"] > 0 for c in chapters)

    # chapter_ready: exactly once per chapter, with the key and duration of GET /books.
    counts = chapter_ready_counts(j.sse, j.render_id)
    assert counts == {(c["id"], c["chapter_key"]): 1 for c in chapters}
    for e in j.sse.of("chapter_ready", render_id=j.render_id):
        c = next(c for c in chapters if c["id"] == e.data["chapter_id"])
        assert e.data["duration_ms"] == c["duration_ms"]
        assert e.data["book_id"] == j.book_id

    # progress: per book, characters only grow per chapter and never exceed the total.
    progress = j.sse.of("progress", book_id=j.book_id)
    assert progress, "no progress events"
    for e in progress:
        assert 0 <= e.data["done_chars"] <= e.data["total_chars"]
    assert len(j.sse.of("book_done", book_id=j.book_id)) == 1

    # eta: the book entered the queue, so at least one eta for it.
    etas = j.sse.of("eta", book_id=j.book_id)
    assert etas, "no eta event for the book"
    assert {"eta_first_listen", "eta_done", "queue_position", "waiting_for_gpu"} <= set(
        etas[0].data
    )

    # GET /processing during the render: stages only move forward, progress within [0, 1].
    stages = [s["stage"] for s in j.processing_samples]
    assert stages == sorted(stages), stages
    assert stages[-1] == 7
    assert any(s in (4, 5, 6) for s in stages), stages
    for s in j.processing_samples:
        assert 0 <= s["progress"] <= 1
        assert s["chapters_total"] == len(chapters)
        assert len(s["chapters"]) == len(chapters)
    ready_counts = [s["chapters_ready"] for s in j.processing_samples]
    assert ready_counts == sorted(ready_counts)

    # Finished: out of the unfinished list; detail says stage 7, progress 1.
    listed = {b["book_id"] for b in api.ok("GET", "/processing")["books"]}
    assert j.book_id not in listed
    card = api.ok("GET", f"/processing/{j.book_id}")
    assert card["progress"] == 1 and card["can_listen_now"] is True
    assert card["has_failed_segments"] is False, "segments were replaced by silence"
    assert card["failed_chapters"] == 0
    assert all(c["status"] == "done" for c in card["chapters"])

    library = {b["id"]: b for b in api.ok("GET", "/books")}
    entry = library[j.book_id]
    assert entry["default_render"] == {
        "id": j.render_id,
        "chapters_total": len(chapters),
        "chapters_done": len(chapters),
    }
    assert api.ok("GET", "/books", params={"q": "Hành trình"})


def test_audio_range_and_timings_match_text(api: Api, rendered: Journey) -> None:
    j = rendered
    for chapter in j.detail["chapters"]:
        urls = api.ok("GET", f"/renders/{j.render_id}/chapters/{chapter['id']}/audio")
        assert urls["chapter_key"] == chapter["chapter_key"]
        assert urls["duration_ms"] == chapter["duration_ms"]
        assert urls["audio_url"].startswith("https://media.localhost/")
        assert f"-{chapter['chapter_key'][:8]}.m4a" in urls["audio_url"]

        # Seeking: HTTP Range gives 206 with Content-Range.
        part = api.http.get(urls["audio_url"], headers={"Range": "bytes=0-1023"})
        assert part.status_code == 206, part.text[:200]
        assert len(part.content) == 1024
        total = int(part.headers["content-range"].rsplit("/", 1)[1])
        assert part.content[4:8] == b"ftyp", "not an MP4/M4A container"
        tail = api.http.get(urls["audio_url"], headers={"Range": f"bytes={total - 100}-"})
        assert tail.status_code == 206 and len(tail.content) == 100
        full = api.http.get(urls["audio_url"])
        assert full.status_code == 200 and len(full.content) == total

        timings = api.http.get(urls["timings_url"])
        expect(timings, 200)
        t = timings.json()
        assert t["chapter_id"] == chapter["id"]
        assert t["chapter_key"] == chapter["chapter_key"]
        assert t["duration_ms"] == chapter["duration_ms"]

        text = api.ok("GET", f"/chapters/{chapter['id']}/text")
        assert text["book_id"] == j.book_id and text["idx"] == chapter["idx"]
        segs = text["segments"]
        assert [(s["idx"], s["para"], s["kind"], s["text"]) for s in t["segments"]] == [
            (s["idx"], s["para"], s["kind"], s["text"]) for s in segs
        ]
        prev_end = 0
        for s in t["segments"]:
            assert prev_end <= s["start_ms"] < s["end_ms"] <= t["duration_ms"]
            prev_end = s["end_ms"]
        if chapter["idx"] == 0:
            assert segs[0]["kind"] == "intro" and segs[0]["para"] == -1

    missing = api.get(f"/renders/{j.render_id}/chapters/{uuid.uuid4()}/audio")
    assert missing.status_code == 404


def test_progress_last_write_wins(api: Api, rendered: Journey) -> None:
    j = rendered
    ch = j.detail["chapters"]
    assert api.get(f"/books/{j.book_id}/progress").status_code == 404
    now = utcnow()
    body = {
        "render_id": j.render_id,
        "chapter_id": ch[1]["id"],
        "position_ms": 1500,
        "speed": 1.5,
        "updated_at": now.isoformat(),
    }
    put = api.ok("PUT", f"/books/{j.book_id}/progress", json=body)
    assert put["applied"] is True
    assert put["progress"]["position_ms"] == 1500 and put["progress"]["speed"] == 1.5

    # An older write from another device loses; the server answers with the winner.
    stale = body | {
        "chapter_id": ch[0]["id"],
        "position_ms": 99,
        "updated_at": (now - timedelta(minutes=5)).isoformat(),
    }
    put = api.ok("PUT", f"/books/{j.book_id}/progress", json=stale)
    assert put["applied"] is False
    assert put["progress"]["chapter_id"] == ch[1]["id"] and put["progress"]["position_ms"] == 1500

    newer = body | {"position_ms": 2500, "updated_at": (now + timedelta(seconds=1)).isoformat()}
    assert api.ok("PUT", f"/books/{j.book_id}/progress", json=newer)["applied"] is True
    got = api.ok("GET", f"/books/{j.book_id}/progress")
    assert got["position_ms"] == 2500 and got["chapter_id"] == ch[1]["id"]

    library = {b["id"]: b for b in api.ok("GET", "/books")}
    assert library[j.book_id]["progress"]["position_ms"] == 2500

    # Validation: chapter of another book / naive timestamp / unknown book.
    wrong = body | {"chapter_id": str(uuid.uuid4())}
    resp = api.put(f"/books/{j.book_id}/progress", json=wrong)
    assert resp.status_code == 422 and error_code(resp) == "invalid_reference"
    naive = body | {"updated_at": now.replace(tzinfo=None).isoformat()}
    assert api.put(f"/books/{j.book_id}/progress", json=naive).status_code == 422
    assert api.put(f"/books/{uuid.uuid4()}/progress", json=body).status_code == 404


def test_bookmarks(api: Api, rendered: Journey) -> None:
    j = rendered
    chapter_id = j.detail["chapters"][2]["id"]
    client_id = str(uuid.uuid4())
    body = {"id": client_id, "chapter_id": chapter_id, "position_ms": 4200, "note": "Đoạn hay"}
    created = api.ok("POST", "/bookmarks", status=201, json=body)
    assert created["id"] == client_id and created["book_id"] == j.book_id
    # Re-sent after a flaky network: same bookmark, no duplicate.
    again = api.ok("POST", "/bookmarks", status=201, json=body | {"note": "changed"})
    assert again["id"] == client_id and again["note"] == "Đoạn hay"
    server_id = api.ok(
        "POST", "/bookmarks", status=201, json={"chapter_id": chapter_id, "position_ms": 10}
    )["id"]

    listed = api.ok("GET", "/bookmarks", params={"book_id": j.book_id})
    assert [b["id"] for b in listed] == [server_id, client_id]  # by chapter, then position

    assert api.delete(f"/bookmarks/{client_id}").status_code == 204
    assert api.delete(f"/bookmarks/{client_id}").status_code == 404
    bad = api.post("/bookmarks", json={"chapter_id": str(uuid.uuid4()), "position_ms": 1})
    assert bad.status_code == 422
    assert [b["id"] for b in api.ok("GET", "/bookmarks", params={"book_id": j.book_id})] == [
        server_id
    ]


def test_settings_notifications(api: Api) -> None:
    prefs = api.ok("GET", "/settings/notifications")
    assert set(prefs) == {"mode", "hide_titles"}
    new = {"mode": "every_chapter", "hide_titles": True}
    assert api.ok("PUT", "/settings/notifications", json=new) == new
    assert api.ok("GET", "/settings/notifications") == new
    assert api.put("/settings/notifications", json={"mode": "loud"}).status_code == 422
    assert api.put("/settings/notifications", json=new | {"x": 1}).status_code == 422
    api.ok("PUT", "/settings/notifications", json={"mode": "milestones", "hide_titles": False})


def test_voice_preview(api: Api) -> None:
    voice = api.ok(
        "POST",
        "/voices",
        status=201,
        json={
            "name": f"Giọng xem thử {uuid.uuid4().hex[:6]}",
            "engine": "fake",
            "params": {"seed": 11},
        },
    )
    assert voice["kind"] == "preset" and voice["engine"] == "fake"
    assert api.get(f"/voices/{voice['id']}/preview").status_code == 404
    queued = api.ok("POST", f"/voices/{voice['id']}/preview", status=202)
    assert queued["queued"] is True
    preview = wait_until(
        lambda: (
            api.get(f"/voices/{voice['id']}/preview").json()
            if api.get(f"/voices/{voice['id']}/preview").status_code == 200
            else None
        ),
        timeout=60,
        what="voice preview",
    )
    audio = api.http.get(preview["url"])
    expect(audio, 200)
    assert len(audio.content) > 1000
    cloned = api.post("/voices", json={"name": "x", "engine": "fake", "kind": "cloned"})
    assert cloned.status_code == 501
    assert api.post(f"/voices/{uuid.uuid4()}/preview").status_code == 404


# --- edits after rendering ------------------------------------------------------------------


def test_lexicon_edit_rerenders_only_the_affected_chapter(api: Api, rendered: Journey) -> None:
    j = rendered
    before = {c["id"]: c for c in api.ok("GET", f"/books/{j.book_id}")["chapters"]}
    target = j.detail["chapters"][1]
    old_urls = api.ok("GET", f"/renders/{j.render_id}/chapters/{target['id']}/audio")

    mark = j.sse.mark()
    put = api.ok(
        "PUT",
        "/lexicon",
        status=202,
        json={"book_id": j.book_id, "entries": [{"term": LEXICON_TERM, "spoken": "Do Bờ Lắc"}]},
    )
    assert put["books_queued"] == 1
    resegmented = j.sse.wait_for("book_resegmented", after=mark, timeout=120, book_id=j.book_id)
    assert resegmented.data["chapters_stale"] == 1
    got = api.ok("GET", "/lexicon", params={"book_id": j.book_id})
    assert got["entries"] == [{"term": LEXICON_TERM, "spoken": "Do Bờ Lắc"}]

    statuses = {c["chapter_id"]: c["status"] for c in render_status(api, j.render_id)["chapters"]}
    assert statuses[target["id"]] in ("stale", "synthesizing", "assembling", "done")

    ev = j.sse.wait_for("chapter_ready", after=mark, timeout=300, chapter_id=target["id"])
    new_key = ev.data["chapter_key"]
    assert new_key != target["chapter_key"]
    wait_render_done(api, j.render_id)

    after = {c["id"]: c for c in api.ok("GET", f"/books/{j.book_id}")["chapters"]}
    for cid, c in after.items():
        if cid == target["id"]:
            assert c["chapter_key"] == new_key
        else:
            assert c["chapter_key"] == before[cid]["chapter_key"], "unaffected chapter changed"
    # Exactly one new chapter_ready, for the edited chapter only.
    new_ready = [e for e in j.sse.events[mark:] if e.event == "chapter_ready"]
    assert [e.data["chapter_id"] for e in new_ready] == [target["id"]]

    new_urls = api.ok("GET", f"/renders/{j.render_id}/chapters/{target['id']}/audio")
    assert new_urls["chapter_key"] == new_key
    assert new_urls["audio_url"].split("?")[0] != old_urls["audio_url"].split("?")[0]
    # Immutable names: a client still holding the old URL keeps playing the old object.
    old = api.http.get(old_urls["audio_url"], headers={"Range": "bytes=0-15"})
    assert old.status_code == 206
    new_timings = api.http.get(new_urls["timings_url"]).json()
    assert new_timings["chapter_key"] == new_key

    # Clean up the scope (resegments again: the chapter goes back to its first key).
    mark = j.sse.mark()
    api.ok("PUT", "/lexicon", status=202, json={"book_id": j.book_id, "entries": []})
    j.sse.wait_for("book_resegmented", after=mark, timeout=120, book_id=j.book_id)
    wait_render_done(api, j.render_id)


def test_second_voice_render(api: Api, rendered: Journey) -> None:
    j = rendered
    voice = api.ok(
        "POST",
        "/voices",
        status=201,
        json={"name": f"Giọng hai {uuid.uuid4().hex[:6]}", "engine": "fake", "params": {"seed": 3}},
    )
    mark = j.sse.mark()
    created = api.ok(
        "POST", f"/books/{j.book_id}/renders", status=201, json={"voice_id": voice["id"]}
    )
    render_id = created["render_id"]
    dup = api.post(f"/books/{j.book_id}/renders", json={"voice_id": voice["id"]})
    assert dup.status_code == 409 and error_code(dup) == "render_exists"

    r = wait_render_done(api, render_id)
    assert r["voice_id"] == voice["id"] and r["is_default"] is False
    first_keys = {
        c["id"]: c["chapter_key"] for c in api.ok("GET", f"/books/{j.book_id}")["chapters"]
    }
    for c in r["chapters"]:
        assert c["chapter_key"] != first_keys[c["chapter_id"]], "voice must change chapter_key"
    counts = chapter_ready_counts(j.sse, render_id)
    assert sorted(counts.values()) == [1] * len(r["chapters"])
    assert j.sse.wait_for("book_done", after=mark, render_id=render_id, timeout=10)

    book = api.ok("GET", f"/books/{j.book_id}")
    assert {x["id"] for x in book["renders"]} == {j.render_id, render_id}
    assert book["default_render_id"] == j.render_id

    # Make it the default: GET /books now reports its keys.
    upd = api.ok("PATCH", f"/renders/{render_id}", json={"is_default": True})
    assert upd["is_default"] is True
    book = api.ok("GET", f"/books/{j.book_id}")
    assert book["default_render_id"] == render_id
    assert {c["id"]: c["chapter_key"] for c in book["chapters"]} == {
        c["chapter_id"]: c["chapter_key"] for c in r["chapters"]
    }
    api.ok("PATCH", f"/renders/{j.render_id}", json={"is_default": True})


def test_delete_book_removes_objects(api: Api, rendered: Journey, stream: SseStream) -> None:
    j = rendered
    book = api.ok("GET", f"/books/{j.book_id}")
    urls: list[str] = [book["cover_url"]]
    for render in book["renders"]:
        for c in render_status(api, render["id"])["chapters"]:
            u = api.ok("GET", f"/renders/{render['id']}/chapters/{c['chapter_id']}/audio")
            urls += [u["audio_url"], u["timings_url"]]
    for url in urls:
        assert api.http.get(url, headers={"Range": "bytes=0-0"}).status_code in (200, 206)

    assert api.delete(f"/books/{j.book_id}").status_code == 204
    assert api.get(f"/books/{j.book_id}").status_code == 404
    assert api.delete(f"/books/{j.book_id}").status_code == 404
    assert api.get(f"/processing/{j.book_id}").status_code == 404
    assert api.ok("GET", "/bookmarks", params={"book_id": j.book_id}) == []

    wait_until(
        lambda: all(object_gone(api, u) for u in urls),
        timeout=60,
        interval=1.0,
        what="book objects deleted from MinIO",
    )
    # The same file can be uploaded again afterwards (new book, new upload URL).
    again = api.post(
        "/books/init",
        json={"sha256": j.epub.sha256, "filename": "x.epub", "size_bytes": len(j.epub.data)},
    )
    expect(again, 201)
    assert again.json()["book"]["id"] != j.book_id
    assert api.ok("POST", f"/processing/{again.json()['book']['id']}/cancel")["book_deleted"]


def test_bad_upload_marks_book_failed(api: Api) -> None:
    epub = make_epub("Tệp hỏng", chapters=1)
    init = api.ok(
        "POST",
        "/books/init",
        status=201,
        json={"sha256": epub.sha256, "filename": "x.epub", "size_bytes": len(epub.data)},
    )
    book_id = init["book"]["id"]
    early = api.post(f"/books/{book_id}/uploaded")
    assert early.status_code == 409 and error_code(early) == "upload_missing"
    # A different body than the declared sha256: MinIO refuses the presigned PUT.
    put = api.http.put(
        init["upload"]["url"], content=epub.data[:-1] + b"x", headers=init["upload"]["headers"]
    )
    assert put.status_code in (400, 403), put.text[:200]
    assert api.post(f"/books/{book_id}/uploaded").status_code == 409
    api.ok("POST", f"/processing/{book_id}/cancel")
    assert api.get(f"/books/{book_id}").status_code == 404
