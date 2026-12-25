"""Property-based tests (hypothesis): cache keys, ETA simulation, chapter timings."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from app.audio.concat import AssemblyItem, assemble_pcm
from app.audio.timings import build_timings
from app.eta.estimate import (
    EstimateParams,
    SynthJob,
    claim_order,
    estimate,
    round_remaining,
)
from app.tts import keys

FAST = settings(max_examples=150, deadline=None)

# ---- tts.keys ----------------------------------------------------------------------------

json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53), max_value=2**53),
    st.floats(allow_nan=False, allow_infinity=False, width=64),
    st.text(max_size=20),
)
json_values = st.recursive(
    json_scalars,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(max_size=8), children, max_size=4),
    ),
    max_leaves=6,
)
params_st = st.dictionaries(st.text(max_size=6), json_values, max_size=4)
KEYS = settings(max_examples=80, deadline=None)
HEX64 = set("0123456789abcdef")


def _reorder(value: Any, rnd: Any) -> Any:
    """Same value, dict insertion order shuffled recursively, integral floats as ints."""
    if isinstance(value, dict):
        items = list(value.items())
        rnd.shuffle(items)
        return {k: _reorder(v, rnd) for k, v in items}
    if isinstance(value, list):
        return [_reorder(v, rnd) for v in value]
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


@KEYS
@given(
    voice_id=st.uuids(),
    engine=st.text(max_size=10),
    version=st.text(max_size=5),
    params=params_st,
    rnd=st.randoms(use_true_random=False),
)
def test_voice_key_is_stable_under_equivalent_params(
    voice_id: uuid.UUID, engine: str, version: str, params: dict[str, Any], rnd: Any
) -> None:
    key = keys.voice_key(voice_id, engine, version, params)
    assert len(key) == 64 and set(key) <= HEX64
    # Same key for: the str form of the id, reordered dicts, int-for-integral-float, and the
    # params after a JSON(B) round trip (what the database gives back).
    assert keys.voice_key(str(voice_id), engine, version, _reorder(params, rnd)) == key
    assert keys.voice_key(voice_id, engine, version, json.loads(json.dumps(params))) == key


@KEYS
@given(a=params_st, b=params_st)
def test_voice_key_distinguishes_different_params(a: dict[str, Any], b: dict[str, Any]) -> None:
    assume(keys.canonical_json(a) != keys.canonical_json(b))
    vid = uuid.UUID(int=1)
    assert keys.voice_key(vid, "e", "1", a) != keys.voice_key(vid, "e", "1", b)


@FAST
@given(voice_key=st.text(min_size=1, max_size=64), a=st.text(), b=st.text())
def test_segment_key_depends_on_voice_and_text(voice_key: str, a: str, b: str) -> None:
    assert keys.segment_key(voice_key, a) == keys.segment_key(voice_key, a)
    if a != b:
        assert keys.segment_key(voice_key, a) != keys.segment_key(voice_key, b)
    assert keys.segment_key(voice_key, a) != keys.segment_key(voice_key + "x", a)


@FAST
@given(
    items=st.lists(
        st.tuples(
            st.text(alphabet="0123456789abcdef", min_size=4, max_size=8), st.integers(0, 5000)
        ),
        min_size=1,
        max_size=8,
    ),
    rnd=st.randoms(use_true_random=False),
)
def test_chapter_key_is_order_and_pause_sensitive(items: list[tuple[str, int]], rnd: Any) -> None:
    key = keys.chapter_key(items)
    assert keys.chapter_key(list(items)) == key
    shuffled = list(items)
    rnd.shuffle(shuffled)
    if shuffled != items:
        assert keys.chapter_key(shuffled) != key
    bumped = [*items[:-1], (items[-1][0], items[-1][1] + 1)]
    assert keys.chapter_key(bumped) != key


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), {1: "x"}, object(), {"a": {2.5j}}])
def test_canonical_json_rejects_unhashable_material(bad: Any) -> None:
    with pytest.raises((TypeError, ValueError)):
        keys.voice_key(uuid.UUID(int=1), "e", "1", {"p": bad})


# ---- ETA ---------------------------------------------------------------------------------

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
RENDERS = [uuid.UUID(int=i) for i in range(1, 4)]
BOOK = uuid.UUID(int=99)


@st.composite
def job_lists(draw: st.DrawFn) -> list[SynthJob]:
    n = draw(st.integers(min_value=1, max_value=12))
    jobs: list[SynthJob] = []
    for i in range(n):
        total = draw(st.integers(min_value=0, max_value=50_000))
        jobs.append(
            SynthJob(
                job_id=i + 1,
                priority=draw(st.integers(min_value=0, max_value=1000)),
                created_at=NOW - timedelta(seconds=draw(st.integers(0, 3600))),
                book_id=BOOK,
                render_id=draw(st.sampled_from(RENDERS)),
                chapter_id=uuid.UUID(int=1000 + i),
                chapter_idx=i,
                total_chars=total,
                done_chars=draw(st.integers(min_value=0, max_value=total)),
                engine="fake",
                voice_key=draw(st.sampled_from(["vk1", "vk2"])),
                running=i == 0 and draw(st.booleans()),
                paused=draw(st.booleans()) and draw(st.booleans()),
            )
        )
    return jobs


params_eta = st.builds(
    EstimateParams,
    rates=st.dictionaries(
        st.tuples(st.just("fake"), st.sampled_from(["vk1", "vk2"])),
        st.floats(min_value=0.5, max_value=5000),
        max_size=2,
    ),
    default_chars_per_sec=st.floats(min_value=1, max_value=500),
    job_overhead_s=st.floats(min_value=0, max_value=30),
    max_inflight=st.integers(min_value=1, max_value=4),
    cold_start_s=st.floats(min_value=0, max_value=120),
    endpoint_idle=st.booleans(),
)


def _etas(jobs: list[SynthJob], params: EstimateParams) -> dict[uuid.UUID, datetime]:
    return {key[1]: eta.ready_at for key, eta in estimate(NOW, jobs, params).chapters.items()}


@FAST
@given(jobs=job_lists(), params=params_eta, data=st.data())
def test_more_remaining_chars_never_makes_any_eta_earlier(
    jobs: list[SynthJob], params: EstimateParams, data: st.DataObject
) -> None:
    i = data.draw(st.integers(min_value=0, max_value=len(jobs) - 1))
    extra = data.draw(st.integers(min_value=1, max_value=10_000))
    j = jobs[i]
    bigger = [*jobs[:i], _replace(j, total_chars=j.total_chars + extra), *jobs[i + 1 :]]
    before, after = _etas(jobs, params), _etas(bigger, params)
    assert before.keys() == after.keys()
    for chapter, eta in before.items():
        assert after[chapter] >= eta
    if not j.halted:
        assert after[j.chapter_id] > before[j.chapter_id]


@FAST
@given(jobs=job_lists(), params=params_eta)
def test_eta_invariants(jobs: list[SynthJob], params: EstimateParams) -> None:
    est = estimate(NOW, jobs, params)
    active = [j for j in claim_order(jobs) if not j.halted]
    # Exactly the non-halted chapters get an ETA, never in the past, ready after synthesis.
    assert {k[1] for k in est.chapters} == {j.chapter_id for j in active}
    for eta in est.chapters.values():
        assert NOW <= eta.synth_done_at <= eta.ready_at
    # Claim order = completion order of synthesis (one job at a time).
    done = [est.chapters[(j.render_id, j.chapter_id)].synth_done_at for j in active]
    assert done == sorted(done)
    # Render ETAs: done = latest chapter; renders listed in first-claim order.
    for render_id, r in est.renders.items():
        mine = [e.ready_at for e in est.chapters.values() if e.render_id == render_id]
        assert r.eta_done == max(mine)
    assert est.render_order == list(dict.fromkeys(j.render_id for j in active))


@FAST
@given(jobs=job_lists(), params=params_eta, factor=st.floats(min_value=1.0, max_value=10.0))
def test_faster_engine_never_delays(
    jobs: list[SynthJob], params: EstimateParams, factor: float
) -> None:
    faster = EstimateParams(
        rates={k: v * factor for k, v in params.rates.items()},
        default_chars_per_sec=params.default_chars_per_sec * factor,
        job_overhead_s=params.job_overhead_s,
        max_inflight=params.max_inflight,
        cold_start_s=params.cold_start_s,
        endpoint_idle=params.endpoint_idle,
    )
    slow, fast = _etas(jobs, params), _etas(jobs, faster)
    for chapter, eta in slow.items():
        # A microsecond of slack: datetime arithmetic rounds float seconds.
        assert fast[chapter] <= eta + timedelta(microseconds=len(jobs))


@FAST
@given(
    a=st.floats(min_value=-10, max_value=10 * 86400),
    b=st.floats(min_value=-10, max_value=10 * 86400),
)
def test_round_remaining_is_monotonic_and_stepped(a: float, b: float) -> None:
    lo, hi = sorted((a, b))
    assert round_remaining(lo) <= round_remaining(hi)
    r = round_remaining(hi)
    assert r % 300 == 0
    assert (r == 0) == (hi <= 0)


def _replace(job: SynthJob, **changes: Any) -> SynthJob:
    from dataclasses import replace

    return replace(job, **changes)


# ---- Timings -----------------------------------------------------------------------------

SR = 8_000


@st.composite
def assembly_items(draw: st.DrawFn) -> list[AssemblyItem]:
    n = draw(st.integers(min_value=1, max_value=15))
    items: list[AssemblyItem] = []
    for i in range(n):
        items.append(
            AssemblyItem(
                idx=i,
                para_idx=i // 3,
                kind="body",
                text_display=draw(st.sampled_from(["", "Câu.", "Một câu dài hơn."])),
                pause_after_ms=draw(st.integers(min_value=0, max_value=2000)),
                wav=None,  # silence of fallback_ms: exact, fast, no decoding
                fallback_ms=draw(st.integers(min_value=0, max_value=5000)),
            )
        )
    return items


@FAST
@given(items=assembly_items(), offset=st.integers(min_value=-500, max_value=500))
def test_timings_are_monotonic_contiguous_and_bounded(
    items: list[AssemblyItem], offset: int
) -> None:
    assembled = assemble_pcm(items, sample_rate=SR)
    raw = assembled.timings
    # Raw timings: one per item, contiguous (next start = end + pause, ±1 ms rounding).
    assert [t.idx for t in raw] == [it.idx for it in items]
    for t, it in zip(raw, items, strict=True):
        assert t.start_ms <= t.end_ms
        assert abs((t.end_ms - t.start_ms) - it.fallback_ms) <= 1
    for prev, nxt, it in zip(raw, raw[1:], items, strict=False):
        assert abs(nxt.start_ms - (prev.end_ms + it.pause_after_ms)) <= 1
    assert raw[0].start_ms == 0
    assert assembled.duration_ms >= raw[-1].end_ms

    doc = build_timings(
        raw,
        chapter_id=uuid.UUID(int=5),
        chapter_key="k" * 64,
        duration_ms=assembled.duration_ms,
        offset_ms=offset,
    )
    segs = doc["segments"]
    # Only items with text are emitted (a leading continuation is dropped).
    assert [s["idx"] for s in segs] == [it.idx for it in items if it.text_display]
    for s in segs:
        assert 0 <= s["start_ms"] <= s["end_ms"] <= doc["duration_ms"]
        assert s["text"]
    for a, b in zip(segs, segs[1:], strict=False):
        assert a["end_ms"] <= b["start_ms"]  # no overlap, monotonic
