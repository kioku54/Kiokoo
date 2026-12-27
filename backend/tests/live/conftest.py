"""Live tests: real calls to paid APIs. Deselected unless the mark expression selects ``live``
(``make test-live`` runs ``pytest -m live tests/live``), like the corpus suite."""

from __future__ import annotations

from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent


def _in_live(item: pytest.Item) -> bool:
    return _HERE in Path(str(item.path)).resolve().parents


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if "live" in (config.option.markexpr or ""):
        return
    deselected = [item for item in items if _in_live(item)]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if not _in_live(item)]
