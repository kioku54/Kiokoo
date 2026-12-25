"""Fixtures for the security tests (marker ``security``).

``egress_guard`` detects any attempt by the code under test to reach the network or read a
local file it has no business reading:

* a Python audit hook records ``socket.connect``/``socket.getaddrinfo``/``open``/subprocess
  events while the guard is armed (Python-level I/O);
* a TCP listener on 127.0.0.1 is offered to the hostile inputs as their "remote" URL, and a
  sentinel file as their ``file://`` target: libxml2 reads files and sockets in C, below the
  audit hooks, so the listener's accept count and the sentinel text appearing in the output
  are the checks for C-level access.
"""

import socket
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

# The API fixtures (app wired to the test Postgres/MinIO, anonymous and logged-in clients).
from tests.integration.api.conftest import anon, app, client, settings  # noqa: F401

SENTINEL_TEXT = "KIOKU_SENTINEL_9f3b2c"


# ---- audit hook (installed once; hooks cannot be removed) ------------------------------------

_events: list[tuple[str, tuple[Any, ...]]] = []
_armed = threading.Event()
_WATCHED = ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.exec")


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not _armed.is_set():
        return
    if event.startswith(_WATCHED):
        _events.append((event, args))
    elif event == "open" and args and isinstance(args[0], str | bytes):
        path = args[0].decode(errors="replace") if isinstance(args[0], bytes) else args[0]
        # Imports and Pillow plugins legitimately open .py/.so files; flag anything else.
        if (
            not path.endswith((".py", ".pyc", ".so", ".pth", ".dylib"))
            and "site-packages" not in path
        ):
            _events.append((event, args))


sys.addaudithook(_audit)


@dataclass
class EgressGuard:
    file_url: str
    net_url: str
    sentinel: Path
    accepted: list[bytes] = field(default_factory=list)

    @property
    def audit_events(self) -> list[tuple[str, tuple[Any, ...]]]:
        return list(_events)

    @contextmanager
    def armed(self) -> Iterator[None]:
        _events.clear()
        _armed.set()
        try:
            yield
        finally:
            _armed.clear()

    def assert_clean(self, *outputs: object) -> None:
        time.sleep(0.05)  # let the listener thread register a late connection
        assert self.accepted == [], f"network access to the listener: {self.accepted!r}"
        assert self.audit_events == [], f"unexpected I/O: {self.audit_events!r}"
        for out in outputs:
            assert SENTINEL_TEXT not in repr(out), "sentinel file content leaked into the output"
            assert "root:" not in repr(out), "/etc/passwd content leaked into the output"


@pytest.fixture
def egress_guard(tmp_path: Path) -> Iterator[EgressGuard]:
    sentinel = tmp_path / "secret.txt"
    sentinel.write_text(SENTINEL_TEXT)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.2)
    port = server.getsockname()[1]
    guard = EgressGuard(
        file_url=sentinel.as_uri(), net_url=f"http://127.0.0.1:{port}/x.dtd", sentinel=sentinel
    )
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.settimeout(0.5)
            try:
                guard.accepted.append(conn.recv(256) or b"<connected>")
            except OSError:
                guard.accepted.append(b"<connected>")
            conn.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield guard
    stop.set()
    thread.join(timeout=2)
    server.close()


# ---- resource bounds -------------------------------------------------------------------------


@dataclass
class Usage:
    seconds: float  # CPU time of this process (robust to a loaded machine, unlike wall time)
    peak_bytes: int


def measure[T](fn: Callable[[], T], *, memory: bool = True) -> tuple[T | BaseException, Usage]:
    """Run ``fn``; return its result (or the exception it raised) with CPU time and peak
    Python heap allocation (tracemalloc: BeautifulSoup trees, strings, Pillow buffers are
    Python-allocated; libxml2's own C allocations are not counted)."""
    if memory:
        tracemalloc.start()
    start = time.process_time()
    try:
        result: T | BaseException = fn()
    except BaseException as exc:  # noqa: BLE001 - the caller inspects it
        if isinstance(exc, KeyboardInterrupt):
            raise
        result = exc
    seconds = time.process_time() - start
    peak = 0
    if memory:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return result, Usage(seconds, peak)
