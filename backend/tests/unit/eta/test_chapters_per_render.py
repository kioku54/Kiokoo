"""``Estimate.chapters_per_render``: the per-render chapter count the Processing view uses.

``processing_list`` used to count each render's chapters by scanning every chapter ETA once
per book (O(books x chapters): ~50% of ``GET /processing`` with 100 books / 2,700 queued
chapters, docs/perf-report.md); it now looks the count up in this one-pass Counter.
"""

import time
import uuid

from app.eta.estimate import EstimateParams, estimate
from tests.unit.eta.test_estimate import NOW, RENDER_A, RENDER_B, SIMPLE, job


def test_counts_chapters_by_render() -> None:
    jobs = [job(i) for i in range(3)] + [job(i, render=RENDER_B) for i in range(5)]
    jobs.append(job(0))  # duplicate job for chapter 0 of A: one chapter
    counts = estimate(NOW, jobs, SIMPLE).chapters_per_render()
    assert counts == {RENDER_A: 3, RENDER_B: 5}
    assert counts.get(uuid.uuid4(), 0) == 0


def test_linear_in_chapters() -> None:
    renders = [uuid.uuid4() for _ in range(100)]
    jobs = [job(i, render=r) for r in renders for i in range(27)]
    est = estimate(NOW, jobs, EstimateParams())
    started = time.process_time()
    counts = est.chapters_per_render()
    assert sum(counts.values()) == 2700
    assert time.process_time() - started < 0.05
