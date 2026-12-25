"""Chaos scenarios on the running stack (architecture Part II §8, "Failure modes").

Each scenario disrupts one component in the middle of a render and then checks that the system
converges: every chapter ends ``done`` exactly once (one ``chapter_ready`` per chapter key,
one finished synth/assemble/push job per chapter), no segment was replaced by silence, no job
is left ``running``, and SSE clients notice the disruption (reconnect and/or ``resync``).

Timings are shortened by docker-compose.system-test.yml: heartbeat 1 s, a job without
heartbeat for 8 s is requeued by the reaper (every 2 s). Each test prints its recovery time.

Out of scope: disk full (needs a size-limited volume for MinIO/Postgres; covered by the
Prometheus disk alerts and the cache/ lifecycle rule, not by recovery logic).
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.system.harness import (
    Api,
    SseStream,
    Stack,
    api_up,
    chapter_ready_counts,
    confirm,
    ingest,
    make_epub,
    render_status,
    wait_render_done,
    wait_until,
)

BATCH_SIZE = 4  # TTS_BATCH_SIZE in docker-compose.system-test.yml


@dataclass
class Render:
    book_id: str
    render_id: str
    chapters: list[dict[str, Any]]


@pytest.fixture(scope="module")
def slow_voice(api: Api) -> str:
    """Fake engine with 0.4 s of simulated GPU time per batch."""
    voice = api.ok(
        "POST",
        "/voices",
        status=201,
        json={
            "name": "Giọng chậm (chaos)",
            "engine": "fake",
            "params": {"seed": 5, "synth_delay_s": 0.4},
        },
    )
    return voice["id"]


@pytest.fixture
def chaos_api(api: Api) -> Iterator[Api]:
    """The shared client, retrying through outages (like the app's retry policy)."""
    api.tolerate_outage = True
    try:
        yield api
    finally:
        api.tolerate_outage = False


def start_render(api: Api, sse: SseStream, voice_id: str, title: str, **book: Any) -> Render:
    detail = ingest(api, sse, make_epub(title, **book))
    render_id = confirm(api, detail["id"], voice_id)
    return Render(detail["id"], render_id, detail["chapters"])


def report(name: str, **numbers: float) -> None:
    parts = ", ".join(f"{k}={v:.1f}s" for k, v in numbers.items())
    print(f"\n[resilience] {name}: {parts}")


def assert_converged(
    api: Api,
    stack: Stack,
    sse: SseStream,
    r: Render,
    *,
    sse_complete: bool = True,
    timeout: float = 240.0,
) -> dict[str, Any]:
    done = wait_render_done(api, r.render_id, timeout=timeout)
    card = api.ok("GET", f"/processing/{r.book_id}")
    assert card["stage"] == 7 and card["progress"] == 1
    assert card["failed_chapters"] == 0
    assert card["has_failed_segments"] is False, "segments were replaced by silence"
    assert card["waiting_for_gpu"] is False

    keys = {(c["chapter_id"], c["chapter_key"]) for c in done["chapters"]}
    counts = chapter_ready_counts(sse, r.render_id)
    dupes = {k: n for k, n in counts.items() if n > 1}
    assert not dupes, f"duplicate chapter_ready: {dupes}"
    assert set(counts) <= keys, "chapter_ready for a key that is not the final one"
    if sse_complete:
        assert set(counts) == keys, f"missing chapter_ready: {keys - set(counts)}"

    # Queue invariants (not visible through the API): nothing left running or queued for the
    # render, and each chapter was synthesized, assembled and announced exactly once.
    def queue_idle() -> bool:
        return stack.sql("SELECT count(*) FROM jobs WHERE status = 'running'") == [["0"]]

    wait_until(queue_idle, timeout=30, interval=1, what="no running jobs")
    leftovers = stack.sql(
        "SELECT kind, status, count(*) FROM jobs "
        f"WHERE render_id = '{r.render_id}' AND status <> 'done' GROUP BY 1, 2"
    )
    assert leftovers == [], f"unfinished jobs: {leftovers}"
    rows = stack.sql(
        "SELECT kind, chapter_id, count(*) FROM jobs "
        f"WHERE render_id = '{r.render_id}' AND status = 'done' GROUP BY 1, 2"
    )
    per_kind: dict[str, dict[str, int]] = {}
    for kind, chapter_id, n in rows:
        per_kind.setdefault(kind, {})[chapter_id] = int(n)
    chapter_ids = {c["chapter_id"] for c in done["chapters"]}
    for kind in ("synth_chapter", "assemble_chapter", "send_push"):
        assert per_kind.get(kind, {}) == dict.fromkeys(chapter_ids, 1), (kind, per_kind.get(kind))
    return done


def chapter_progress(api: Api, r: Render, chapter_id: str) -> tuple[int, int, str]:
    c = next(
        c for c in render_status(api, r.render_id)["chapters"] if c["chapter_id"] == chapter_id
    )
    return c["done_chars"], c["total_chars"] or 0, c["status"]


def synth_logs(stack: Stack, chapter_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    logs = [x for x in stack.logs("dispatcher") if x.get("chapter_id") == chapter_id]
    plans = [x for x in logs if x.get("event") == "synth.plan"]
    batches = [x for x in logs if x.get("event") == "synth.batch"]
    return plans, batches


# --- scenarios ------------------------------------------------------------------------------


def test_dispatcher_killed_mid_chapter(
    chaos_api: Api, stack: Stack, sse: SseStream, slow_voice: str
) -> None:
    api = chaos_api
    r = start_render(
        api,
        sse,
        slow_voice,
        "Chaos: dispatcher",
        chapters=2,
        paragraphs=24,
        sentences_per_paragraph=4,
    )
    ch0 = r.chapters[0]["id"]

    def midway() -> bool:
        done, total, _ = chapter_progress(api, r, ch0)
        return total > 0 and 0.2 <= done / total <= 0.7

    wait_until(midway, timeout=60, interval=0.2, what="chapter 1 half synthesized")
    stack.kill("dispatcher")
    killed_at = time.monotonic()
    done_at_kill, total, status = chapter_progress(api, r, ch0)
    assert status == "synthesizing" and 0 < done_at_kill < total
    time.sleep(2)
    stack.start("dispatcher")
    stack.wait_running("dispatcher")

    sse.wait_for("chapter_ready", chapter_id=ch0, timeout=300)
    recovered_s = time.monotonic() - killed_at
    assert_converged(api, stack, sse, r)

    # Cached segments were reused: the run after the restart planned only what was missing,
    # and in total each segment was synthesized once (plus at most the batch in flight).
    plans, batches = synth_logs(stack, ch0)
    assert len(plans) >= 2, plans
    first, last = plans[0], plans[-1]
    assert first["missing"] == first["segments"]
    assert 0 < last["missing"] < first["segments"], (first, last)
    synthesized = sum(b["ok"] for b in batches)
    assert synthesized <= first["segments"] + BATCH_SIZE, (synthesized, first["segments"])
    report(
        "dispatcher killed mid-chapter",
        recovered_chapter_ready_after_kill=recovered_s,
    )
    print(
        f"[resilience]   segments={first['segments']} missing_after_restart={last['missing']} "
        f"synthesized_total={synthesized}"
    )


def test_worker_killed_during_assemble(
    chaos_api: Api, stack: Stack, sse: SseStream, voice_id: str
) -> None:
    api = chaos_api
    r = start_render(
        api,
        sse,
        voice_id,
        "Chaos: worker",
        chapters=1,
        paragraphs=16,
        sentences_per_paragraph=4,
    )

    def assembling() -> bool:
        rows = stack.sql(
            "SELECT count(*) FROM jobs WHERE kind = 'assemble_chapter' AND status = 'running' "
            f"AND render_id = '{r.render_id}'"
        )
        return rows == [["1"]]

    wait_until(assembling, timeout=300, interval=0.1, what="assemble running")
    stack.kill("worker")
    killed_at = time.monotonic()
    assert not sse.of("chapter_ready", render_id=r.render_id), "assembly finished before the kill"
    time.sleep(1)
    stack.start("worker")
    stack.wait_running("worker")
    sse.wait_for("chapter_ready", render_id=r.render_id, timeout=300)
    recovered_s = time.monotonic() - killed_at
    assert_converged(api, stack, sse, r)
    report("worker killed during assemble", chapter_ready_after_kill=recovered_s)


def test_postgres_restart_mid_render(
    chaos_api: Api, stack: Stack, sse: SseStream, slow_voice: str
) -> None:
    api = chaos_api
    r = start_render(api, sse, slow_voice, "Chaos: postgres", chapters=6, paragraphs=4)
    sse.wait_for("chapter_ready", render_id=r.render_id, timeout=300)
    mark = sse.mark()
    restarted_at = time.monotonic()
    stack.restart("postgres")
    stack.wait_running("postgres", healthy=True)
    up_s = time.monotonic() - restarted_at

    # The API's LISTEN connection reconnects and tells clients to reload.
    resync = sse.wait_for("resync", after=mark, timeout=60)
    assert resync.data["reason"] == "reconnected"
    resync_s = resync.at - restarted_at
    # What the app does after a resync: reload the state; it covers every event seen so far.
    seen = {e.data["chapter_id"] for e in sse.of("chapter_ready", render_id=r.render_id)}
    card = api.ok("GET", f"/processing/{r.book_id}")
    assert card["chapters_ready"] >= len(seen)
    # Rendering continues: a chapter finishes after the restart.
    sse.wait_for("chapter_ready", after=mark, render_id=r.render_id, timeout=300)
    next_chapter_s = time.monotonic() - restarted_at
    # Events committed while the API was not listening may be lost: GET is the source of truth.
    assert_converged(api, stack, sse, r, sse_complete=False)
    report(
        "postgres restart mid-render",
        postgres_healthy=up_s,
        resync_event=resync_s,
        next_chapter_ready=next_chapter_s,
    )


def test_minio_paused_during_synth(
    chaos_api: Api, stack: Stack, sse: SseStream, slow_voice: str
) -> None:
    api = chaos_api
    r = start_render(api, sse, slow_voice, "Chaos: minio", chapters=3, paragraphs=6)
    sse.wait_for("progress", book_id=r.book_id, timeout=60)
    stack.pause("minio")
    paused_at = time.monotonic()
    try:
        # The API keeps answering while object storage is frozen (no I/O on these paths).
        card = api.ok("GET", f"/processing/{r.book_id}")
        assert card["stage"] in (4, 5, 6)
        time.sleep(20)
    finally:
        stack.unpause("minio")
    resumed_at = time.monotonic()
    done = assert_converged(api, stack, sse, r)
    report(
        "minio paused 20 s during synth",
        paused=resumed_at - paused_at,
        book_done_after_unpause=time.monotonic() - resumed_at,
    )
    assert len(done["chapters"]) == 3


def test_api_stopped_with_sse_client(
    chaos_api: Api, stack: Stack, sse: SseStream, slow_voice: str
) -> None:
    api = chaos_api
    r = start_render(
        api, sse, slow_voice, "Chaos: api", chapters=10, paragraphs=4, sentences_per_paragraph=4
    )
    sse.wait_for("chapter_ready", render_id=r.render_id, timeout=300)
    ready_before = api.ok("GET", f"/processing/{r.book_id}")["chapters_ready"]
    mark = sse.mark()
    stopped_at = time.monotonic()
    stack.stop("api", timeout_s=20)
    drop = sse.wait_for("_disconnected", after=mark, timeout=30)
    time.sleep(5)
    stack.start("api")
    api_up(api)
    back = sse.wait_for("_connected", after=mark, timeout=60)
    assert back.connection > drop.connection or back.connection >= 2
    reconnect_s = back.at - stopped_at

    # The app reloads GET /processing after a reconnect: workers kept rendering meanwhile.
    card = api.ok("GET", f"/processing/{r.book_id}")
    assert card["chapters_ready"] >= ready_before
    if card["stage"] != 7:
        sse.wait_for(
            "chapter_ready", after=sse.events.index(back), render_id=r.render_id, timeout=300
        )
    assert_converged(api, stack, sse, r, sse_complete=False)
    report("api stopped with an SSE client", sse_reconnected=reconnect_s)


def test_tts_endpoint_unavailable_then_back(
    chaos_api: Api, stack: Stack, sse: SseStream, voice_id: str
) -> None:
    api = chaos_api
    stack.stop("tts-endpoint", timeout_s=2)
    try:
        stack.recreate("dispatcher", env={"SYSTEST_TTS_KIND": "local"})
        r = start_render(api, sse, voice_id, "Chaos: no GPU", chapters=2)

        def waiting() -> bool:
            listing = api.ok("GET", "/processing")
            card = next(b for b in listing["books"] if b["book_id"] == r.book_id)
            return listing["waiting_for_gpu"] and card["waiting_for_gpu"]

        wait_until(waiting, timeout=60, interval=0.5, what="waiting_for_gpu in /processing")
        listing = api.ok("GET", "/processing")
        assert listing["waiting_since"] is not None
        card = api.ok("GET", f"/processing/{r.book_id}")
        assert card["chapters_ready"] == 0 and card["failed_chapters"] == 0
        time.sleep(3)
        assert api.ok("GET", f"/processing/{r.book_id}")["chapters_ready"] == 0

        stack.start("tts-endpoint")
        back_at = time.monotonic()
        sse.wait_for("book_done", book_id=r.book_id, timeout=300)
        done_s = time.monotonic() - back_at
        assert_converged(api, stack, sse, r)
        assert api.ok("GET", "/processing")["waiting_for_gpu"] is False
        report("TTS endpoint unavailable, then back", book_done_after_endpoint_start=done_s)
    finally:
        stack.start("tts-endpoint")
        stack.recreate("dispatcher", env={"SYSTEST_TTS_KIND": "inprocess"})
