"""``python -m app.jobs.worker``: argument parsing and role wiring (no database: the worker's
run loop, engine and storage factories are stubbed)."""

import asyncio
import signal
from typing import Any

import pytest

from app.core import db, storage
from app.core.config import Settings
from app.jobs import worker as worker_mod
from app.jobs.worker import ROLE_KINDS, Role, Worker, _amain, _parse_args


class FakeEngine:
    disposed = False

    async def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"engine": FakeEngine()}

    async def fake_run(self: Worker) -> None:
        seen["worker"] = self

    monkeypatch.setattr(Worker, "run", fake_run)
    monkeypatch.setattr(db, "get_engine", lambda: seen["engine"])
    monkeypatch.setattr(db, "get_sessionmaker", lambda: "sessionmaker")
    monkeypatch.setattr(storage, "get_storage", lambda: "storage")
    return seen


@pytest.mark.parametrize("role", list(Role))
async def test_amain_wires_the_role(stubbed: dict[str, Any], role: Role) -> None:
    settings = Settings(database_url="postgresql+psycopg://u:p@db/kioku")
    loop = asyncio.get_running_loop()
    try:
        await _amain(_parse_args(["--role", role.value, "--concurrency", "3"]), settings)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
    w: Worker = stubbed["worker"]
    assert w.kinds == tuple(ROLE_KINDS[role]) and w.concurrency == 3
    assert w.listen == settings.database_url
    assert w.name.startswith(f"{role}@")
    # Only the worker role runs the maintenance scheduler (one place, advisory-locked).
    assert bool(w.periodic_tasks) is (role is Role.WORKER)
    assert stubbed["engine"].disposed


@pytest.mark.parametrize(("flag", "port"), [([], 9101), (["--metrics-port", "0"], None)])
def test_main_starts_metrics_unless_disabled(
    monkeypatch: pytest.MonkeyPatch, flag: list[str], port: int | None
) -> None:
    started: list[int] = []
    ran: list[Any] = []
    monkeypatch.setattr(worker_mod, "start_http_server", started.append)
    monkeypatch.setattr(worker_mod, "get_settings", lambda: Settings(worker_metrics_port=9101))

    def fake_run(coro: Any) -> None:
        ran.append(coro)
        coro.close()

    monkeypatch.setattr(worker_mod.asyncio, "run", fake_run)
    worker_mod.main(["--role", "dispatcher", *flag])
    assert started == ([port] if port else [])
    assert len(ran) == 1


def test_bad_arguments_exit() -> None:
    with pytest.raises(SystemExit):
        _parse_args(["--role", "nope"])
    with pytest.raises(SystemExit):
        _parse_args([])
