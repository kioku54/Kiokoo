"""Processing screen actions (architecture §9.1): pause/resume, lookahead, prioritize, cancel,
resume a cancelled render, retry; and the failure path of a book that cannot be parsed."""

import time
from typing import Any

from tests.system.harness import (
    Api,
    SseStream,
    Stack,
    chapter_ready_counts,
    confirm,
    expect,
    ingest,
    make_epub,
    make_textless_epub,
    render_status,
    upload,
    utcnow,
    wait_render_done,
    wait_until,
)


def _statuses(api: Api, render_id: str) -> dict[str, str]:
    return {c["chapter_id"]: c["status"] for c in render_status(api, render_id)["chapters"]}


def _done_ids(api: Api, render_id: str) -> set[str]:
    return {cid for cid, status in _statuses(api, render_id).items() if status == "done"}


def _settle(api: Api, stack: Stack, render_id: str) -> dict[str, str]:
    """Chapter statuses once the render's in-flight jobs have stopped.

    After pause or cancel nothing of the render can be claimed any more; a batch or an
    assembly already running still finishes. Whether a job runs is not visible through the
    API, so this reads the jobs table.
    """

    def idle() -> bool:
        rows = stack.sql(
            f"SELECT count(*) FROM jobs WHERE render_id = '{render_id}' AND status = 'running'"
        )
        return rows == [["0"]]

    wait_until(idle, timeout=300, interval=0.5, what="in-flight jobs to stop")
    return _statuses(api, render_id)


def _ready_order(sse: SseStream, render_id: str, after: int) -> list[str]:
    return [
        e.data["chapter_id"]
        for e in sse.events[after:]
        if e.event == "chapter_ready" and e.data["render_id"] == render_id
    ]


def _card(api: Api, book_id: str) -> dict[str, Any]:
    return api.ok("GET", f"/processing/{book_id}")


def test_pause_lookahead_prioritize_cancel_resume(
    api: Api, stack: Stack, sse: SseStream, voice_id: str
) -> None:
    epub = make_epub("Sách thao tác", chapters=8, paragraphs=3, sentences_per_paragraph=4)
    book = ingest(api, sse, epub)
    book_id = book["id"]
    chapters = book["chapters"]
    render_id = confirm(api, book_id, voice_id)

    # Pause right away: work in flight stops after its batch / assembly, then nothing moves.
    paused = api.ok("POST", f"/processing/{book_id}/pause")
    assert paused["action"] == "pause" and paused["renders_changed"] == 1
    assert _card(api, book_id)["paused"] is True
    at_pause = _settle(api, stack, render_id)
    assert "synthesizing" not in at_pause.values(), at_pause
    frozen = {cid for cid, st in at_pause.items() if st == "done"}
    assert len(frozen) < len(chapters), "the whole book rendered before the pause"
    time.sleep(3)
    assert _statuses(api, render_id) == at_pause, "render kept going while paused"

    # Lookahead: the listener jumps to chapter 5 -> chapters 6 and 7 are synthesized before
    # every other chapter that had not started (chapter 1 included: priority 10 > 5).
    mark = sse.mark()
    put = api.ok(
        "PUT",
        f"/books/{book_id}/progress",
        json={
            "render_id": render_id,
            "chapter_id": chapters[4]["id"],
            "position_ms": 0,
            "updated_at": utcnow().isoformat(),
        },
    )
    assert put["applied"] is True
    resumed = api.ok("POST", f"/processing/{book_id}/resume")
    assert resumed["renders_changed"] == 1
    assert _card(api, book_id)["paused"] is False

    pending = {cid for cid, st in at_pause.items() if st == "pending"}
    want = {chapters[5]["id"], chapters[6]["id"]} & pending
    late = pending - want
    wait_until(
        lambda: want <= set(_ready_order(sse, render_id, mark)),
        timeout=300,
        what="lookahead chapters ready",
    )
    order = _ready_order(sse, render_id, mark)
    first_late = min((order.index(c) for c in late if c in order), default=len(order))
    assert all(order.index(c) < first_late for c in want), (order, want, late)

    # Prioritize: every remaining chapter of the book moves to the front.
    prio = api.ok("POST", f"/processing/{book_id}/prioritize")
    assert prio["action"] == "prioritize"
    card = _card(api, book_id)
    if card["stage"] != 7:
        assert prio["jobs_changed"] >= 1
        assert card["queue_position"] in (None, 1)

    # Cancel: in-flight work finishes, then nothing moves; the card says cancelled.
    cancel = api.ok("POST", f"/processing/{book_id}/cancel")
    assert cancel["book_deleted"] is False and cancel["book_status"] == "ready"
    stopped = _settle(api, stack, render_id)
    assert render_status(api, render_id)["cancelled"] is True
    if any(st != "done" for st in stopped.values()):
        # A chapter waiting for assembly is released too (regression: it stayed assembling).
        assert set(stopped.values()) <= {"done", "pending", "stale"}, stopped
        assert _card(api, book_id)["cancelled"] is True
        time.sleep(3)
        assert _statuses(api, render_id) == stopped

    # Same voice again: the cancelled render resumes and finishes every chapter.
    again = api.ok("POST", f"/books/{book_id}/renders", status=201, json={"voice_id": voice_id})
    assert again["render_id"] == render_id
    done = wait_render_done(api, render_id, timeout=300)
    assert done["cancelled"] is False

    # Retry on a healthy book is a no-op.
    retry = api.ok("POST", f"/processing/{book_id}/retry")
    assert retry["book_status"] == "ready"

    counts = chapter_ready_counts(sse, render_id)
    keys = {(c["chapter_id"], c["chapter_key"]) for c in done["chapters"]}
    assert set(counts) == keys and set(counts.values()) == {1}, counts
    api.ok("DELETE", f"/books/{book_id}", status=204)


def test_prioritize_single_chapter(api: Api, stack: Stack, sse: SseStream, voice_id: str) -> None:
    epub = make_epub("Sách mở chương", chapters=6)
    book = ingest(api, sse, epub)
    book_id, chapters = book["id"], book["chapters"]
    render_id = confirm(api, book_id, voice_id)
    api.ok("POST", f"/processing/{book_id}/pause")
    at_pause = _settle(api, stack, render_id)
    last = chapters[-1]["id"]
    assert at_pause[last] == "pending"

    # Opening a chapter without audio: 409 not_ready for the URLs, then prioritize it.
    resp = api.get(f"/renders/{render_id}/chapters/{last}/audio")
    assert resp.status_code == 409
    mark = sse.mark()
    pr = api.ok("POST", f"/renders/{render_id}/chapters/{last}/prioritize")
    assert pr["status"] == "pending" and pr["jobs_reprioritized"] + pr["job_enqueued"] >= 1
    api.ok("POST", f"/processing/{book_id}/resume")

    # It is synthesized before every other chapter that had not started.
    sse.wait_for("chapter_ready", after=mark, timeout=300, chapter_id=last)
    order = _ready_order(sse, render_id, mark)
    others = {cid for cid, st in at_pause.items() if st == "pending"} - {last}
    assert not (others & set(order[: order.index(last)])), (order, others)
    expect(api.get(f"/renders/{render_id}/chapters/{last}/audio"), 200)
    wait_render_done(api, render_id, timeout=300)
    api.ok("DELETE", f"/books/{book_id}", status=204)


def test_unparseable_book_fails_and_retry(api: Api, sse: SseStream) -> None:
    mark = sse.mark()
    out = upload(api, make_textless_epub())
    book_id = out["id"]
    failed = sse.wait_for("book_failed", after=mark, timeout=60, book_id=book_id)
    assert failed.data["reason"]
    card = next(b for b in api.ok("GET", "/processing")["books"] if b["book_id"] == book_id)
    assert card["status"] == "failed" and card["failed_reason"]

    mark = sse.mark()
    retry = api.ok("POST", f"/processing/{book_id}/retry")
    assert retry["book_status"] == "uploaded" and retry["jobs_changed"] >= 1
    sse.wait_for("book_failed", after=mark, timeout=60, book_id=book_id)
    assert api.ok("GET", f"/books/{book_id}")["status"] == "failed"

    # Cancel before confirmation removes the book.
    cancel = api.ok("POST", f"/processing/{book_id}/cancel")
    assert cancel["book_deleted"] is True and cancel["book_status"] is None
    assert api.get(f"/books/{book_id}").status_code == 404
