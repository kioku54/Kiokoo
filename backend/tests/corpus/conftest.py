"""Corpus suite wiring: opt-in with ``-m corpus`` and a per-book summary at the end.

The suite needs the downloaded books (``python -I tests/corpus/fetch.py``) and takes minutes,
so it is deselected from the default run unless the mark expression selects ``corpus``
(``make test-corpus`` runs ``pytest -m corpus tests/corpus``).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.corpus import corpus

_HERE = Path(__file__).resolve().parent


def _in_corpus(item: pytest.Item) -> bool:
    return _HERE in Path(str(item.path)).resolve().parents


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if "corpus" in (config.option.markexpr or ""):
        return
    deselected = [item for item in items if _in_corpus(item)]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if not _in_corpus(item)]


_ROWS: dict[str, dict[str, object]] = {}
_FAILED: set[str] = set()
_STARTED: dict[str, float] = {}


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):  # type: ignore[no-untyped-def]
    book_id = getattr(item, "callspec", None) and item.callspec.params.get("book_id")  # type: ignore[attr-defined]
    if isinstance(book_id, str):
        _STARTED.setdefault(book_id, time.perf_counter())
    try:
        return (yield)
    except BaseException:
        if isinstance(book_id, str):
            _FAILED.add(book_id)
        raise


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:  # type: ignore[no-untyped-def]
    if not _STARTED:
        return
    rows = []
    for book in corpus.manifest():
        if book.id not in _STARTED:
            continue
        try:
            row = corpus.summary_row(book.id)
        except Exception as exc:  # the summary must never hide the real failures
            row = {"id": book.id, "result": f"summary error: {exc}"}
        row.setdefault("result", "FAIL" if book.id in _FAILED else "pass")
        rows.append(row)
    if not rows:
        return
    corpus.CACHE.mkdir(exist_ok=True)
    (corpus.CACHE / "corpus-report.json").write_text(
        json.dumps(rows, indent=2, ensure_ascii=False) + "\n", "utf-8"
    )
    tr = terminalreporter
    tr.section("corpus summary")
    header = (
        f"{'book':34} {'result':6} {'parse_s':>7} {'chap':>5} {'cover':>6} {'noise':>5}"
        f" {'segs':>6} {'seg_s':>6} {'digits':>6} {'roman':>5} {'abbr':>5}"
    )
    tr.write_line(header)
    for r in rows:
        tr.write_line(
            f"{r['id']:34} {str(r.get('result'))[:6]:6} {r.get('parse_s', ''):>7} "
            f"{r.get('chapters', ''):>5} {r.get('coverage', ''):>6} {r.get('noise', ''):>5} "
            f"{r.get('segments', ''):>6} {r.get('segment_s', ''):>6} {r.get('digits', '-'):>6} "
            f"{r.get('roman_headings', '-'):>5} {r.get('abbreviations', '-'):>5}"
        )
    tr.write_line(f"(full rows: {corpus.CACHE / 'corpus-report.json'})")
