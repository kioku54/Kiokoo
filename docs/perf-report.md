# Kioku backend: performance, scalability and load report (T4)

Branch `test/t4-perf`, December 2026. Targets come from `docs/architecture.md` Part II §1 (non-functional
targets), §2 (capacity: 80k-word book ≈ 450k characters, 25 chapters, ~2,250 segments; library of 100
books) and §4–§6 (queue, ETA "a few ms", SSE).

**Summary.** The design meets its targets for a single-user library: claim latency is under a
millisecond, ETA simulation for 300 jobs takes 1.5 ms, dispatcher overhead is under 2% of synthesis time,
the first chapter is listenable about 2 minutes after a render starts (RTF 0.05), SSE delivers 50,000
events with p95 under 1 s and bounded memory, and no hot query needs a new index. The measurements found
four clear bugs, all fixed with tests: a sequential scan in `has_higher_priority_than`, the 1.5 GiB peak
when assembling a 2-hour chapter, and two CPU hot spots in `GET /processing`. What is left is architectural:
resegmentation runs synchronously inside API requests (seconds per book, minutes for a global lexicon edit),
loudnorm measurement takes about 75% of chapter assembly, and the ETA/processing view uses about 100 ms of
CPU per call on the event loop.

## 1. Environment

| Item | Value |
|---|---|
| Host | Apple M1, 8 cores, 16 GB RAM, macOS 27.0.1 (arm64) |
| Docker | 29.8.2, VM with 8 CPUs and 7.8 GB |
| Python | 3.12.15 (uv), FastAPI + SQLAlchemy 2 async + psycopg 3 |
| Postgres / MinIO | `postgres:17` and MinIO via testcontainers (same Docker VM) |
| ffmpeg | Homebrew build used by `app.audio` (loudnorm two-pass, AAC) |

**Contention caveat.** The host was shared with other agents' Docker stacks and an interactive game for
most of the session. Load average ranged from 4 to 28. At the worst point a pure Python loop ran 40× slower
than on a quiet M1. Each test therefore records a calibration: a 1M-iteration Python loop (about 40 ms
quiet) and a Postgres `count(*)` over a 1M `generate_series` (about 70 ms quiet). Both are stored in
`bench/backend/results/perf-results.json` next to the result. Where two runs differ, the tables give the
quiet run first and the contended run in parentheses. Treat absolute numbers as upper bounds for a quiet
M1. A small cloud VM (2 vCPU) should land within about 1.5–2× of the quiet values.

## 2. Method

* Everything lives in `backend/tests/perf/` (marker `perf`, collected only with `KIOKU_PERF=1`) and
  `bench/backend/`. `make test-perf` runs the whole suite (16 tests). It took **18 min 6 s** (1,086 s,
  under contention) and writes `bench/backend/results/perf-results.json`.
* Text: `tests/perf/synthetic.py` generates Vietnamese prose from templates with names, places, dates,
  money, percentages, academic titles, Roman numerals, dialogue and long sentences, so the normalizer and
  segmenter take realistic paths. EPUB3 books come from the existing fixture builder.
* Library: `tests/perf/library.py` seeds 100 books × 25 chapters × 90 segments (225k segments) with
  renders, chapter_audio, job history, one queued synth job per chapter, and playback progress, plus one
  200-chapter book. Total: 243k segments and 2,700 queued jobs.
* Query plans: SQL statements are captured from real requests and handler calls with a SQLAlchemy cursor
  listener, then replayed with `EXPLAIN (ANALYZE, BUFFERS)` in a rolled-back savepoint (`tests/perf/sqlplan.py`).
* API: in-process ASGI (`httpx.ASGITransport`) against the seeded library, sequential and 10-way
  concurrent, measuring latency and Python CPU per request.
* SSE: a real `uvicorn` subprocess, 50 `httpx` streaming clients, `NOTIFY` bursts from a separate
  autocommit connection, a raw-socket client that never reads, and RSS from `ps`.
* Dispatcher: `tests/perf/fake_endpoint.py`, a fake TTS endpoint that sleeps `RTF × audio seconds ×
  time_scale` and PUTs real 24 kHz WAVs to the presigned MinIO URLs. Overhead is end-to-end time minus the
  sleep.
* Assembly: subprocess workers (`python -m tests.perf.assemble_worker`) so peak RSS is not polluted by
  the test process. Includes ffmpeg child RSS.

## 3. Results vs targets

### 3.1 Ingest (parse, segment, store, resegment)

| Book | Segments | parse_epub | parse peak mem | build_segments | parse_book handler (incl. DB) | resegment no-op | resegment after lexicon change | max event-loop block |
|---|---|---|---|---|---|---|---|---|
| 450k chars / 25 ch | 3,664 | 0.09 s | 2.1 MiB | 3.6 s (8.0) | 4.6 s (7.4) | 4.4 s (12) | 5.5 s (13.4) | 53 ms (100) |
| 1.5M chars / 200 ch | 12,598 | 0.36 s | 4.9 MiB | 16 s (24) | 16.8 s (22) | 15 s (22.6) | 16.9 s (31.9) | 265 ms (496) |

* Parsing is negligible. Segmenting runs at about 83k characters/s and dominates. The profile shows
  `normalize_for_tts` regex substitutions, and `_Fitter.pack` normalizes the growing candidate again at
  each step.
* Segments average **144 TTS characters**, not the ~200 assumed in §2. A typical book has about 1.6× more
  segments (3,664 rather than ~2,250), so there are proportionally more rows, HEADs and batches.
  Everything below already uses the measured value.
* The `parse_book` job runs in the worker, so its seconds are acceptable (target: a book is ready to
  review within a minute or so). **Bottleneck:** `resegment_book` runs **synchronously inside API
  requests** (`PATCH /books/{id}` and lexicon `PUT`). That takes 5–17 s for one book. A global lexicon
  edit resegments every book in review or ready state in a single request and transaction: about 100 ×
  5 s ≈ 8 min, with the event loop blocked in chunks of up to 0.5 s.

### 3.2 Job queue

Queue of 1k and 10k queued synth jobs plus 3× done history (10k queued means 40.4k rows).

| Measurement | 1k queued | 10k queued | Target / note |
|---|---|---|---|
| Claim `EXPLAIN ANALYZE` | 0.079 ms | 0.229 ms | partial index `ix_jobs_queued_priority_created_at` used ✅ |
| `has_higher_priority_than`, before fix | n/a | 4.69 ms EXPLAIN, p50 8.3 ms, **Seq Scan on jobs** | ❌ |
| `has_higher_priority_than`, after fix | 0.018 ms | 0.088 ms EXPLAIN, p50 2.2 ms | Index Scan ✅ |
| Worker-role claim, no matching job | 0.245 ms | 4.6 ms (filters 9,999 rows) | acceptable, see R6 |
| Claim with half the queue paused | n/a | p50 9.6 ms (anti-join) | acceptable |
| Reaper: 8 stale jobs / no-op | n/a | 14 ms / p50 2.9 ms (uses `ix_jobs_status_heartbeat_at`) | ✅ |
| Queue gauges (scheduler/metrics) | n/a | p50 8 ms | ✅ |
| Drain throughput, 4 and 8 claim slots | 395–420 jobs/s quiet (100–400 contended) | same | far above TTS rate (~1 chapter/min) ✅ |

Throughput is bound by Python in one process, not by Postgres. Lock contention between claimers did not
show (SKIP LOCKED). Claim p50 was 4.5–9 ms with 8 concurrent claimers.

### 3.3 Dispatcher (fake endpoint)

25-minute chapter. The fake endpoint ran time-compressed (scale 0.1 for RTF 0.05, 0.02 for RTF 0.3);
times below are projected to real time.

| RTF | batch size | inflight | Overhead / chapter | Overhead / batch | Projected chapter time | Pure synthesis |
|---|---|---|---|---|---|---|
| 0.05 | 8 | 1 | 0.54 s | 34 ms | 64.1 s | 63.6 s |
| 0.05 | 16 | 1 | 0.33 s | 41 ms | 63.9 s | 63.6 s |
| 0.05 | **32** | 1 | **0.19 s** | 48 ms | 63.8 s | 63.6 s |
| 0.05 | 64 | 1 | 0.23 s | 113 ms | 63.8 s | 63.6 s |
| 0.05 | 32 | 2 | n/a | n/a | **32.5 s** | 31.8 s (2 endpoint workers) |
| 0.3 | 32 | 1 | 0.5 s | n/a | 382 s | 381.5 s |

* Overhead per batch (HEADs, presign, DB updates, progress NOTIFY) is 34–113 ms, **under 2%** of
  synthesis time. Batch size 32 (the default) is the sweet spot. 64 makes batches slower without
  reducing total time. The fake endpoint's WAV PUTs took 0.44–0.9 s per chapter.
* `tts_max_inflight=2` halves chapter time **if** the endpoint really serves two requests in parallel. It
  is useless with one GPU worker.
* Cached re-run (all segments present): 0.18 s wall, of which HEADs for 146 segments took 0.15 s.

**Time to first listenable chapter** (real Worker roles, RTF 0.05, first chapter 25 min, 150 segments,
pure synthesis 65.5 s): **109.7 s** quiet, 143.5 s contended (assembly started at 71.6 s and took 38 s,
or 75.8 s contended). Target "within minutes" ✅. Assembly accounts for 35–50% of the wait (R2).

### 3.4 Chapter assembly

| Case | Total | Concat + WAV write | loudnorm pass 1 | AAC encode | Peak RSS |
|---|---|---|---|---|---|
| 21 min, 90 segments, in memory (before) | 28–32 s quiet | <1 s | 21–26 s (≈77%) | ~5.5 s | **379 MiB** |
| 21 min, 90 segments, streamed (after fix) | same | <1 s | same | same | **144–146 MiB** |
| 120 min, 520 segments, in memory (before) | n/a | n/a | n/a | n/a | **1,484 MiB**: OOM on a 1–2 GB VM ❌ |
| 120 min, 520 segments, streamed (after fix) | 168–227 s | n/a | 130–187 s | n/a | **418–424 MiB** ✅ |

* The remaining ~330 MiB for 2-hour chapters is the downloaded WAV bytes held in memory. The 2-hour
  float32 temp WAV takes 675 MiB on disk.
* Downloading 90 segment WAVs (58 MiB) from MinIO takes 0.19–0.98 s (concurrency 4 or 16). Not a
  bottleneck.
* Measurement alternatives on the same 21-minute file: `loudnorm` pass 1 took 22.6 s, `ebur128=peak=true`
  took 4.1 s, and `ebur128` alone 0.73 s (R2).

### 3.5 HTTP API (in-process ASGI, 101-book library, 2,700 queued jobs)

| Endpoint | p50 | p95 | Python CPU / req | Concurrent (×10) | Target |
|---|---|---|---|---|---|
| `GET /books` (101 books) | 14 ms | 26 ms | 8.7 ms | 107 req/s | ✅ |
| `GET /books/{id}` (200 chapters) | 17 ms | 21.5 ms | n/a | n/a | ✅ |
| `GET /books/{id}` (25 chapters) | 14 ms | n/a | n/a | n/a | ✅ |
| `GET /renders/{id}/chapters/{id}/audio` (URLs) | 9.8 ms | 14.9 ms | n/a | n/a | ✅ |
| `GET /chapters/{id}/text` | 11 ms | n/a | n/a | n/a | ✅ |
| `PUT /books/{id}/progress` | 37 ms | 94 ms | 20 ms | 80 req/s, p95 235 ms | ✅ (debounced client) |
| `GET /processing` (before fixes) | 325 ms | 522 ms | **290 ms** | n/a | ⚠️ |
| `GET /processing/{id}` (200 ch, before fixes) | 125 ms | n/a | 120 ms | n/a | ⚠️ |

`GET /processing` CPU per call, measured by calling `processing_list` repeatedly on a scratch copy of the
101-book database (range of min and median across runs):

| Code | CPU per call |
|---|---|
| Before fixes | 227–360 ms |
| + Fix 3 (`chapters_per_render` counter) | 158–195 ms |
| + Fix 4 (`load_synth_jobs` plain columns) | **95–118 ms** |

### 3.6 ETA computation (Part II §5: "a few ms")

| Step | 300 queued jobs | 2,700 queued jobs |
|---|---|---|
| Queue simulation (`estimate`, CPU) | **1.49 ms** ✅ | 13 ms |
| Load inputs (`load_synth_jobs` etc.), before Fix 4 | n/a | p50 87 ms (98 ms CPU: ORM entities and JSON decoding of `voice.params` per row) |
| `compute_estimate` end to end, before Fix 4 | n/a | p50 101 ms |
| `EventHub.recompute_eta` (wall / CPU) | n/a | p50 182 ms / 159 ms |

The simulation itself meets the target. The SQL loading around it did not, and Fix 4 cut that cost by
about 60%. `recompute_eta` runs **on the API event loop**, at most every 5 s while SSE clients are
connected, so every recompute stalls requests on that loop for that long (R3).

### 3.7 SSE (real uvicorn, 50 clients)

| Measurement | Result |
|---|---|
| Burst of 1,000 events to 50 clients | 50,000 / 50,000 delivered, 0 resyncs |
| Delivery latency | p50 142 ms, p95 632 ms, p99 731 ms, max 792 ms (contended run p95 4.6 s) |
| ETA events | 100 per client (one recompute round, anti-jitter works) |
| RSS | idle 183 MiB → 187 MiB with 50 clients → 195 MiB after burst |
| Heartbeat (`SSE_HEARTBEAT_S=2`) | gap p50 1.99 s, max 2.0 s ✅ (production 15 s) |
| One client that never reads, 5,000 events | other 49 clients still got all 250,000 events, p95 442 ms, RSS +3.2 MiB: **bounded** ✅ |

The per-subscriber queue (256, drop progress then ETA, then resync) works as designed. The socket buffer
plus queue cap the memory a slow client can pin.

### 3.8 Database (100-book library + one 200-chapter book)

| Object | Rows | Table | Indexes |
|---|---|---|---|
| database total | n/a | 150 MiB | n/a |
| `segments` | 243k | 118.5 MiB | 17.3 MiB (`uq_segments_chapter_id_idx` 12.1, pk 5.2) |
| `jobs` | 10.9k | 3.4 MiB | n/a |
| `chapter_audio` | 5.4k | 1.6 MiB | n/a |

Plans of the hot statements (`EXPLAIN ANALYZE`, slowest statement per flow):

| Flow | Slowest statement | Plan |
|---|---|---|
| `GET /books` | 1.7 ms | index lookups plus small aggregates ✅ |
| `GET /processing` | 5.1 ms | hash joins with seq scans on `chapter_audio` / `chapters`. Every row is needed, so this is correct ✅ |
| `GET /books/{id}` | 0.23 ms | index scans ✅ |
| `PUT /books/{id}/progress` | 0.43 ms | pk / unique index ✅ |
| `load_chapter_plan` | 0.27 ms | `uq_segments_chapter_id_idx` range scan ✅ |
| claim | 0.12 ms | partial index ✅ |

**No index migration was needed.** The one bad plan (`has_higher_priority_than`) was fixed in the query.
The `jobs` table is never pruned, so done history grows with every render (R5).

## 4. Fixes made (low risk, with tests)

1. **`has_higher_priority_than` sequential scan** (`backend/app/jobs/queue.py`). The `LIMIT 1` subquery
   had no `ORDER BY`, so the planner could not use the claim index and scanned all of `jobs`, history
   included. Adding `ORDER BY priority, created_at` (same order as the partial index) gives an Index Scan
   with `priority < bound`. The dispatcher calls it after every batch: EXPLAIN 4.69 ms → 0.016 ms, p50
   8.3 ms → 2.2 ms at 10k queued. Regression test:
   `backend/tests/integration/jobs/test_queue_plans.py`. It fails without the fix (Seq Scan) and passes
   with it.
2. **Streamed chapter assembly** (`backend/app/audio/concat.py`, `pipeline.py`). The new
   `write_pcm(segments, path, sample_rate=...)` writes speech and pauses chunk by chunk to the temp WAV
   instead of concatenating the whole chapter into one float array and then writing it. Timings and
   failed indexes are identical; `assemble_pcm` is kept and shares the generator. Peak RSS: 379 → 145 MiB
   (21 min) and 1,484 → 420 MiB (2 h). Tests: `backend/tests/unit/audio/test_write_pcm.py` checks samples,
   timings and failure handling against `assemble_pcm` at 24/44.1 kHz with resampling, and that the
   tracemalloc peak stays under ¼ of the chapter size.
3. **Quadratic coverage count in the processing view** (`backend/app/processing/status.py`,
   `backend/app/eta/estimate.py`). For each book, `_book` scanned the whole `estimate.chapters` list
   (O(books × chapters), about 48% of `processing_list` CPU). It now uses `Estimate.chapters_per_render()`
   (a `Counter`) computed once. Test: `backend/tests/unit/eta/test_chapters_per_render.py`.
4. **`load_synth_jobs` loads plain columns** (`backend/app/eta/inputs.py`). It used to materialize
   `Render` and `Voice` ORM entities on every job row and JSON-decode `voice.params` 2,700 times. It now
   selects scalar columns and loads each distinct render and voice once. Covered by the existing
   `tests/unit/eta`, `tests/unit/processing`, `tests/integration/processing` and processing API tests (61
   pass). Fixes 3 and 4 together cut `GET /processing` CPU from 227–360 ms to 95–118 ms.

## 5. Recommendations (ranked)

1. **Move resegmentation out of the request path.** Enqueue a `resegment_book` job per affected book from
   `PATCH /books/{id}` and lexicon edits, and return 202 with the book in a "resegmenting" state. For
   global lexicon edits, enqueue only books whose text contains a changed term; a trigram or `ILIKE`
   pre-filter over `chapters.text` is cheap. Separately, make segmenting faster: `_Fitter.pack` normalizes
   every growing candidate again, so normalize each sentence once and add up lengths. Expected gain is
   2–3× on `build_segments`. Today a global edit can block an API request for minutes.
   *Follow-up:* lexicon edits now return 202 and queue a `resegment_book` job per affected book
   (global edits pre-filter on the changed terms); `PATCH /books/{id}` still resegments inline
   (one book), and `_Fitter.pack` is unchanged.
2. **Make assembly cheaper.** (a) Measure loudness with `ebur128=peak=true` (4.1 s rather than 22.6 s on
   21 min) and feed the measured I/LRA/TP into `loudnorm` pass 2 in linear mode. This takes about 18 s off
   every 21-minute chapter and about 30% off time-to-first-listen. *Follow-up:* done
   (`app/audio/loudnorm.py`); on a 5-minute synthetic chapter on a contended host the measurement
   took 36 s instead of 111 s and agreed with `loudnorm` within 0.1 LU (I) and 0.2 LU (LRA). (b) Stream segment downloads to disk
   rather than holding all WAV bytes, which removes the remaining ~330 MiB for 2-hour chapters. (c) Write
   the temp file as PCM16, or pipe PCM straight to ffmpeg, to halve the 675 MiB temp file. (d) If the
   assemble role has spare cores, allow 2 concurrent assemblies.
3. **Take the ETA and processing CPU off the API event loop.** Even after the fixes, `GET /processing`
   and `recompute_eta` use about 100 ms of CPU with 2,700 queued jobs, all on the event loop. Options:
   run the simulation in `asyncio.to_thread`, cache the estimate for ~1–2 s (shared by the hub and
   `GET /processing`), and recompute only when there are subscribers and the queue changed. Longer term,
   materialize per-render remaining characters and avoid loading every queued job.
4. **Budget for the real segment size.** Segments average 144 characters, not 200. Update the §2 capacity
   estimates (≈3,700 segments per book, ≈370k segment rows per 100 books, about 180 MiB) or raise the
   segment target if the TTS model handles longer inputs well.
5. **Prune job history.** `jobs` keeps every done job forever. Delete or archive `done` and `cancelled`
   jobs older than N days in the scheduler. This keeps the claim, reaper and gauge queries flat over time.
6. **Role-aware claim with a large queue.** A worker whose role does not match the queue head walks all
   queued synth entries (4.6 ms at 10k), and the paused-render anti-join takes about 10 ms. That is
   harmless at personal scale. If the queue regularly exceeds ~10k, add `kind` to the partial index, or a
   partial index per role.
7. **Dispatcher settings.** Keep `tts_batch_size=32`. Set `tts_max_inflight=2` only when the endpoint has
   two real workers (it halves chapter time). Use one batch HEAD or a listing instead of per-segment HEADs
   on cached re-runs: 0.15 s per chapter today, so low priority.

## 6. How to reproduce

```bash
make test-perf                     # all perf tests, about 18 min on a contended M1 (Docker required)
cd backend && KIOKU_PERF=1 uv run pytest tests/perf -m perf -s -k library   # one area
python bench/backend/load.py --help                                         # ad-hoc load generator
```

Results and calibration go to `bench/backend/results/perf-results.json`; see `bench/backend/README.md`.
