# Backend performance benchmarks

Results and analysis: [`docs/perf-report.md`](../../docs/perf-report.md).

## Performance test suite

```sh
make test-perf        # = cd backend && KIOKU_PERF=1 uv run pytest tests/perf -m perf -s
```

Needs Docker (testcontainers: Postgres 17 + MinIO, random ports, removed afterwards).
`backend/tests/perf/` is not collected by the default `pytest` run (`KIOKU_PERF` unset).
Every test prints `[perf] <section>: {...}` and the session writes everything, plus the
environment, per-test calibration and the `EXPLAIN (ANALYZE, BUFFERS)` plans, to
`results/perf-results.json`. To run a part:
`cd backend && KIOKU_PERF=1 uv run pytest tests/perf -m perf -s -k queue`; sections of
tests not run are kept from the previous file.

| File | Measures (task T4) |
| --- | --- |
| `test_ingest.py` | `parse_epub`, `build_segments`, `parse_book` handler, `resegment_book` (450k/25 ch, 1.5M/200 ch) |
| `test_queue.py` | claim latency and throughput (1k/10k queued, 4/8 slots), plans, preemption check, reaper, gauges |
| `test_dispatcher.py` | per-batch overhead vs batch size / inflight, cached re-run, time to first listen (RTF 0.05, real time) |
| `test_assemble.py` | assembly time and peak RSS (21-min and 2-hour chapters), segment download |
| `test_library.py` | API latency on a 100-book library, ETA cost, table/index sizes, hot query plans |
| `test_sse.py` | 50 SSE clients on a real uvicorn: burst latency, slow client, heartbeat |

**Calibration.** Each test records how long a fixed Python loop and a fixed Postgres query
took right before it (`calibration.per_test`), next to quiet-machine references. Wall-clock
numbers measured while the host is busy are inflated by roughly the ratio between the two;
CPU-time figures (`python_cpu_*`, `*_cpu_ms`) and `EXPLAIN` execution times are much less
affected.

## Scripts

`load.py` (run from `backend/`: `uv run python ../bench/backend/load.py ...`):

* `login` – print an access token;
* `get` – async HTTP load on one GET endpoint (`-n` requests, `-c` concurrent);
* `sse` – keep N `/events` streams open; count events, heartbeat spacing, reconnects;
* `epub` – write the synthetic Vietnamese test EPUB (e.g. 450k chars / 25 chapters).

`python -m tests.perf.assemble_worker MINUTES SEGMENTS [stream|inmemory]` (from `backend/`)
assembles one synthetic chapter in a fresh process and prints phase times and peak RSS.
