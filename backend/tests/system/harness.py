"""Harness for the black-box system tests: HTTPS client, SSE reader, stack control, EPUBs.

The tests talk to Caddy exactly like the mobile app: ``https://api.localhost`` for the API and
presigned ``https://media.localhost`` URLs for files. Caddy listens on a non-default loopback
port, so connections to ``*.localhost:443`` are routed to ``127.0.0.1:<SYSTEST_HTTPS_PORT>``
below the HTTP layer: the Host header and the TLS SNI stay unchanged (presigned URLs are signed
for the host, and Caddy picks its site by SNI).

``Stack`` drives ``docker compose`` for the chaos scenarios and reads the ``jobs`` table with
``psql`` for invariants the API does not expose (no orphan running jobs). Everything the app
can observe is checked through HTTP only.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import ssl
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpcore
import httpx

from tests.fixtures.build_epubs import Item, Ref, build_epub, nav_doc, opf, xhtml

API_HOST = "api.localhost"
MEDIA_HOST = "media.localhost"
API = f"https://{API_HOST}/api/v1"


# --- configuration ------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    project: str
    env_file: str
    compose_files: list[str]
    https_port: int
    ca_file: str
    username: str
    password: str

    @classmethod
    def from_env(cls) -> Config:
        env = os.environ
        return cls(
            project=env["SYSTEST_PROJECT"],
            env_file=env["SYSTEST_ENV_FILE"],
            compose_files=env["SYSTEST_COMPOSE_FILES"].split(":"),
            https_port=int(env["SYSTEST_HTTPS_PORT"]),
            ca_file=env["SYSTEST_CA"],
            username=env["SYSTEST_USERNAME"],
            password=env["SYSTEST_PASSWORD"],
        )


# --- HTTP ---------------------------------------------------------------------------------


class _LoopbackBackend(httpcore.SyncBackend):
    """Connect ``*.localhost:443`` to Caddy's published loopback port (like curl --resolve)."""

    def __init__(self, https_port: int) -> None:
        self.https_port = https_port

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        if host.endswith(".localhost") and port == 443:
            host, port = "127.0.0.1", self.https_port
        return super().connect_tcp(host, port, timeout, local_address, socket_options)


def http_client(cfg: Config, *, timeout: float = 30.0) -> httpx.Client:
    ctx = ssl.create_default_context(cafile=cfg.ca_file)
    transport = httpx.HTTPTransport(verify=ctx)
    # httpx has no --resolve: swap the connection pool for one with the loopback backend.
    transport._pool = httpcore.ConnectionPool(  # noqa: SLF001
        ssl_context=ctx, network_backend=_LoopbackBackend(cfg.https_port)
    )
    return httpx.Client(transport=transport, timeout=timeout)


class ApiError(AssertionError):
    pass


class Api:
    """The app's API client: bearer token, refresh on 401, honours 429 ``Retry-After``.

    ``tolerate_outage`` makes requests retry on connection errors and 502/503/504 (used while
    a chaos scenario has the API or the database down).
    """

    def __init__(self, cfg: Config, *, device_name: str = "system-test") -> None:
        self.cfg = cfg
        self.http = http_client(cfg)
        self.device_name = device_name
        self.device_id: str | None = None
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.tolerate_outage = False
        self._lock = threading.Lock()

    def close(self) -> None:
        self.http.close()

    # -- auth --

    def login(self) -> dict[str, Any]:
        body = {
            "username": self.cfg.username,
            "password": self.cfg.password,
            "device_name": self.device_name,
        }
        resp = self.request("POST", "/auth/login", json=body, auth=False)
        expect(resp, 200)
        self._store(resp.json())
        return resp.json()

    def refresh(self) -> dict[str, Any]:
        resp = self.request(
            "POST", "/auth/refresh", json={"refresh_token": self.refresh_token}, auth=False
        )
        expect(resp, 200)
        self._store(resp.json())
        return resp.json()

    def refresh_after_401(self, used_token: str | None) -> None:
        """Refresh once per expired access token, whichever thread notices first: refreshing
        twice with the same refresh token would look like token theft and revoke the device."""
        with self._lock:
            if self.access_token == used_token:
                self.refresh()

    def _store(self, pair: dict[str, Any]) -> None:
        self.device_id = pair["device_id"]
        self.access_token = pair["access_token"]
        self.refresh_token = pair["refresh_token"]

    def auth_headers(self) -> dict[str, str]:
        assert self.access_token, "not logged in"
        return {"Authorization": f"Bearer {self.access_token}"}

    # -- requests --

    def request(
        self, method: str, path: str, *, auth: bool = True, deadline_s: float = 120.0, **kw: Any
    ) -> httpx.Response:
        url = path if path.startswith("https://") else API + path
        end = time.monotonic() + deadline_s
        refreshed = False
        extra_headers = dict(kw.pop("headers", None) or {})
        while True:
            headers = dict(extra_headers)
            used_token = self.access_token
            if auth:
                headers.update(self.auth_headers())
            try:
                resp = self.http.request(method, url, headers=headers, **kw)
            except httpx.TransportError:
                if not self.tolerate_outage or time.monotonic() > end:
                    raise
                time.sleep(0.5)
                continue
            if resp.status_code == 429 and time.monotonic() < end:
                time.sleep(min(float(resp.headers.get("Retry-After", "2")), 30.0))
                continue
            if (
                resp.status_code in (502, 503, 504)
                and self.tolerate_outage
                and time.monotonic() < end
            ):
                time.sleep(0.5)
                continue
            if resp.status_code == 401 and auth and not refreshed and self.refresh_token:
                self.refresh_after_401(used_token)
                refreshed = True
                continue
            return resp

    def get(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("POST", path, **kw)

    def put(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("PUT", path, **kw)

    def patch(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("PATCH", path, **kw)

    def delete(self, path: str, **kw: Any) -> httpx.Response:
        return self.request("DELETE", path, **kw)

    def ok(self, method: str, path: str, status: int = 200, **kw: Any) -> Any:
        resp = self.request(method, path, **kw)
        expect(resp, status)
        return resp.json() if resp.content else None


def expect(resp: httpx.Response, status: int) -> None:
    if resp.status_code != status:
        raise ApiError(
            f"{resp.request.method} {resp.request.url.path} -> {resp.status_code} "
            f"(want {status}): {resp.text[:500]}"
        )


def error_code(resp: httpx.Response) -> str | None:
    try:
        return resp.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


# --- SSE ----------------------------------------------------------------------------------


@dataclass
class SseEvent:
    event: str
    data: dict[str, Any]
    id: str | None
    at: float = field(default_factory=time.monotonic)
    connection: int = 0


class SseStream:
    """``GET /events`` in a background thread, reconnecting like the app does.

    Every received event is appended to ``events``. Connection changes are recorded as
    pseudo-events ``_connected`` / ``_disconnected`` so tests can see outages. Pings are
    counted in ``pings``.
    """

    def __init__(self, api: Api, *, reconnect_delay_s: float = 1.0) -> None:
        self.api = api
        self.reconnect_delay_s = reconnect_delay_s
        self.events: list[SseEvent] = []
        self.pings = 0
        self.connections = 0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._client = http_client(api.cfg, timeout=30.0)
        self._thread = threading.Thread(target=self._run, name="sse", daemon=True)

    def __enter__(self) -> SseStream:
        self._thread.start()
        self.wait_for("_connected", timeout=30)
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        self._client.close()
        self._thread.join(timeout=10)

    def _record(self, ev: SseEvent) -> None:
        with self._cond:
            self.events.append(ev)
            self._cond.notify_all()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._read_once()
            except Exception as exc:  # any network error: reconnect
                if self._stop.is_set():
                    return
                self._record(SseEvent("_disconnected", {"error": repr(exc)}, None))
            else:
                self._record(SseEvent("_disconnected", {"error": "eof"}, None))
            self._stop.wait(self.reconnect_delay_s)

    def _read_once(self) -> None:
        used_token = self.api.access_token
        headers = self.api.auth_headers() | {"Accept": "text/event-stream"}
        with self._client.stream(
            "GET", API + "/events", headers=headers, timeout=httpx.Timeout(30.0, read=20.0)
        ) as resp:
            if resp.status_code == 401:
                self.api.refresh_after_401(used_token)
                raise ApiError("SSE 401, token refreshed")
            expect_stream(resp)
            self.connections += 1
            conn = self.connections
            self._record(SseEvent("_connected", {}, None, connection=conn))
            event, data, ev_id = "message", "", None
            for line in resp.iter_lines():
                if self._stop.is_set():
                    return
                if line == "":
                    if data:
                        self._record(SseEvent(event, json.loads(data), ev_id, connection=conn))
                    event, data, ev_id = "message", "", None
                elif line.startswith(":"):
                    self.pings += 1
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data += line[5:].strip()
                elif line.startswith("id:"):
                    ev_id = line[3:].strip()

    # -- queries --

    def of(self, event: str, **match: Any) -> list[SseEvent]:
        with self._cond:
            return [
                e
                for e in self.events
                if e.event == event and all(e.data.get(k) == v for k, v in match.items())
            ]

    def wait_for(
        self,
        event: str,
        *,
        timeout: float = 60.0,
        after: int = 0,
        where: Callable[[SseEvent], bool] | None = None,
        **match: Any,
    ) -> SseEvent:
        """The first matching event at index >= ``after`` (an index into ``events``)."""
        end = time.monotonic() + timeout
        with self._cond:
            while True:
                for e in self.events[after:]:
                    if (
                        e.event == event
                        and all(e.data.get(k) == v for k, v in match.items())
                        and (where is None or where(e))
                    ):
                        return e
                remaining = end - time.monotonic()
                if remaining <= 0:
                    seen = sorted({e.event for e in self.events[after:]})
                    raise AssertionError(f"no SSE {event} {match} within {timeout}s (saw {seen})")
                self._cond.wait(remaining)

    def mark(self) -> int:
        with self._cond:
            return len(self.events)


def expect_stream(resp: httpx.Response) -> None:
    if resp.status_code != 200:
        resp.read()
        raise ApiError(f"SSE -> {resp.status_code}: {resp.text[:300]}")
    assert resp.headers["content-type"].startswith("text/event-stream")


# --- stack control ------------------------------------------------------------------------


class Stack:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def compose_cmd(self) -> list[str]:
        cmd = ["docker", "compose", "-p", self.cfg.project, "--env-file", self.cfg.env_file]
        for f in self.cfg.compose_files:
            cmd += ["-f", f]
        return cmd

    def compose(self, *args: str, env: dict[str, str] | None = None, timeout: float = 300.0) -> str:
        proc = subprocess.run(
            [*self.compose_cmd(), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=os.environ | (env or {}),
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker compose {' '.join(args)} failed:\n{proc.stderr[-2000:]}")
        return proc.stdout

    def container(self, service: str) -> str:
        cid = self.compose("ps", "-a", "-q", service).strip()
        assert cid, f"no container for {service}"
        return cid.splitlines()[0]

    def docker(self, *args: str, timeout: float = 120.0) -> str:
        proc = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker {' '.join(args)} failed:\n{proc.stderr[-2000:]}")
        return proc.stdout

    def kill(self, service: str) -> None:
        self.docker("kill", self.container(service))

    def pause(self, service: str) -> None:
        self.docker("pause", self.container(service))

    def unpause(self, service: str) -> None:
        self.docker("unpause", self.container(service))

    def start(self, service: str) -> None:
        self.docker("start", self.container(service))

    def stop(self, service: str, timeout_s: int = 10) -> None:
        self.docker("stop", "-t", str(timeout_s), self.container(service))

    def restart(self, service: str) -> None:
        self.docker("restart", self.container(service))

    def recreate(self, service: str, env: dict[str, str] | None = None) -> None:
        """Recreate one service (e.g. with another ``SYSTEST_TTS_KIND``), no dependencies."""
        self.compose("up", "-d", "--no-deps", "--force-recreate", "--wait", service, env=env)

    def health(self, service: str) -> str:
        out = self.docker(
            "inspect",
            "-f",
            "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
            self.container(service),
        )
        return out.strip()

    def wait_running(self, service: str, *, healthy: bool = False, timeout: float = 180.0) -> None:
        """Container running (and its healthcheck passing when ``healthy``).

        Healthchecks of the backend roles have 15-30 s intervals and lag behind on a busy
        machine: tests mostly wait for the observable behaviour instead (e.g. ``api_up``).
        """

        def ok() -> bool:
            state = self.health(service)
            return state == "running healthy" if healthy else state.startswith("running")

        what = f"{service} {'healthy' if healthy else 'running'}"
        wait_until(ok, timeout=timeout, interval=1.0, what=what)

    def logs(self, service: str, since: str | None = None) -> list[dict[str, Any]]:
        """JSON log lines of a service (production logging is JSON)."""
        args = ["logs", "--no-color", "--no-log-prefix"]
        if since:
            args += ["--since", since]
        out = self.compose(*args, service)
        lines: list[dict[str, Any]] = []
        for raw in out.splitlines():
            raw = raw.strip()
            if raw.startswith("{"):
                with contextlib.suppress(ValueError):
                    lines.append(json.loads(raw))
        return lines

    def sql(self, query: str) -> list[list[str]]:
        out = self.compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "audiobook",
            "-d",
            "audiobook",
            "-v",
            "ON_ERROR_STOP=1",
            "-At",
            "-F",
            "\t",
            "-c",
            query,
        )
        return [line.split("\t") for line in out.splitlines() if line]


# --- waiting ------------------------------------------------------------------------------


def wait_until[T](
    fn: Callable[[], T | None | bool],
    *,
    timeout: float = 60.0,
    interval: float = 0.5,
    what: str = "condition",
) -> T:
    end = time.monotonic() + timeout
    last_exc: Exception | None = None
    while True:
        try:
            value = fn()
            if value:
                return value  # type: ignore[return-value]
        except (AssertionError, httpx.HTTPError, ApiError) as exc:
            last_exc = exc
        if time.monotonic() > end:
            raise AssertionError(f"timed out after {timeout}s waiting for {what}") from last_exc
        time.sleep(interval)


@contextlib.contextmanager
def timer() -> Iterator[Callable[[], float]]:
    start = time.monotonic()
    yield lambda: time.monotonic() - start


def utcnow() -> datetime:
    return datetime.now(UTC)


# --- EPUBs --------------------------------------------------------------------------------

_TEXT = (
    "buổi sáng trời trong lạnh gió nhẹ thổi qua hàng cây ven sông người lữ khách dừng chân "
    "bên quán nước nhỏ nhìn dòng xe chậm rãi chiếc đò ngang chở mấy bà con đi chợ phiên tiếng "
    "chim hót vang trên mái ngói rêu phong cô bé ôm cuốn sách cũ mỉm cười nắng vàng rực rỡ "
    "phủ cánh đồng lúa chín ông lão kể chuyện ngày xưa làng quê yên bình mùa thu"
)
_WORDS = _TEXT.split()


def sentences(rng: random.Random, n: int, *, min_words: int = 6, max_words: int = 14) -> list[str]:
    out = []
    for _ in range(n):
        words = rng.choices(_WORDS, k=rng.randint(min_words, max_words))
        out.append(" ".join(words).capitalize() + ".")
    return out


@dataclass
class EpubBook:
    data: bytes
    title: str
    chapter_titles: list[str]

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def make_epub(
    title: str,
    *,
    chapters: int = 3,
    paragraphs: int = 3,
    sentences_per_paragraph: int = 3,
    extra: dict[int, str] | None = None,
    author: str = "Tác Giả Thử",
    seed: int | None = None,
) -> EpubBook:
    """An EPUB 3 with ``chapters`` nav entries, unique bytes (random identifier).

    ``extra[i]`` is appended as one more paragraph of chapter ``i`` (lexicon terms, ...).
    """
    rng = random.Random(seed)
    uid = uuid.uuid4()
    titles = [f"Chương {i + 1}" for i in range(chapters)]
    files: dict[str, str | bytes] = {}
    items = [Item("nav", "nav.xhtml", properties="nav")]
    spine = []
    toc = []
    for i, ch_title in enumerate(titles):
        paras = [" ".join(sentences(rng, sentences_per_paragraph)) for _ in range(paragraphs)]
        if extra and i in extra:
            paras.append(extra[i])
        body = f"<h1>{ch_title}</h1>" + "".join(f"<p>{p}</p>" for p in paras)
        href = f"Text/ch{i + 1:03d}.xhtml"
        files[f"OEBPS/{href}"] = xhtml(body, ch_title)
        items.append(Item(f"ch{i + 1}", href))
        spine.append(Ref(f"ch{i + 1}"))
        toc.append(f'<li><a href="{href}">{ch_title}</a></li>')
    files["OEBPS/nav.xhtml"] = nav_doc("<ol>" + "".join(toc) + "</ol>")
    metadata = (
        f'    <dc:identifier id="uid">urn:uuid:{uid}</dc:identifier>\n'
        f"    <dc:title>{title}</dc:title>\n"
        f"    <dc:creator>{author}</dc:creator>\n"
        "    <dc:language>vi</dc:language>"
    )
    files["OEBPS/content.opf"] = opf(metadata=metadata, items=items, spine=spine)
    return EpubBook(build_epub(files), title, titles)


def make_textless_epub() -> EpubBook:
    """Parses to "no readable text": the book becomes ``failed`` (unique bytes)."""
    uid = uuid.uuid4()
    files: dict[str, str | bytes] = {
        "OEBPS/Text/cover.xhtml": xhtml("<div></div>"),
    }
    metadata = (
        f'    <dc:identifier id="uid">urn:uuid:{uid}</dc:identifier>\n'
        "    <dc:title>Không chữ</dc:title>\n    <dc:language>vi</dc:language>"
    )
    files["OEBPS/content.opf"] = opf(
        metadata=metadata, items=[Item("cover", "Text/cover.xhtml")], spine=[Ref("cover")]
    )
    return EpubBook(build_epub(files), "Không chữ", [])


# --- app flows ----------------------------------------------------------------------------


def upload(api: Api, book: EpubBook, filename: str = "book.epub") -> dict[str, Any]:
    """``books/init`` -> PUT to the presigned URL with the returned headers -> ``uploaded``."""
    init = api.post(
        "/books/init",
        json={"sha256": book.sha256, "filename": filename, "size_bytes": len(book.data)},
    )
    expect(init, 201)
    body = init.json()
    assert body["book"]["status"] == "uploading"
    target = body["upload"]
    assert target["method"] == "PUT"
    assert target["url"].startswith(f"https://{MEDIA_HOST}/")
    put = api.http.put(target["url"], content=book.data, headers=target["headers"])
    assert put.status_code == 200, put.text[:300]
    return api.ok("POST", f"/books/{body['book']['id']}/uploaded")


SEEDED_VOICE = "Giọng mặc định (fake)"  # app.voices.service.DEFAULT_PRESET_NAME


def default_voice_id(api: Api) -> str:
    """The preset created by ``python -m app.cli seed-voices``."""
    voices = [v for v in api.ok("GET", "/voices") if v["name"] == SEEDED_VOICE]
    assert len(voices) == 1, "seed-voices did not create the default voice"
    return voices[0]["id"]


def ingest(api: Api, sse: SseStream, book: EpubBook, *, timeout: float = 180.0) -> dict[str, Any]:
    """Upload and wait for ``book_ready_for_review``; returns ``GET /books/{id}``."""
    mark = sse.mark()
    out = upload(api, book)
    assert out["status"] == "uploaded"
    sse.wait_for("book_ready_for_review", after=mark, timeout=timeout, book_id=out["id"])
    detail = api.ok("GET", f"/books/{out['id']}")
    assert detail["status"] == "review"
    return detail


def confirm(api: Api, book_id: str, voice_id: str) -> str:
    return api.ok("POST", f"/books/{book_id}/confirm", json={"voice_id": voice_id})["render_id"]


def render_status(api: Api, render_id: str) -> dict[str, Any]:
    return api.ok("GET", f"/renders/{render_id}")


def wait_render_done(api: Api, render_id: str, *, timeout: float = 180.0) -> dict[str, Any]:
    def done() -> dict[str, Any] | None:
        r = render_status(api, render_id)
        return r if all(c["status"] == "done" for c in r["chapters"]) else None

    return wait_until(done, timeout=timeout, interval=1.0, what=f"render {render_id} done")


def chapter_ready_counts(sse: SseStream, render_id: str) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for e in sse.of("chapter_ready", render_id=render_id):
        k = (e.data["chapter_id"], e.data["chapter_key"])
        counts[k] = counts.get(k, 0) + 1
    return counts


def api_up(api: Api, timeout: float = 180.0) -> None:
    """The API answers through Caddy again (what the app sees)."""

    def up() -> bool:
        try:
            return api.http.get(f"https://{API_HOST}/healthz", timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    wait_until(up, timeout=timeout, interval=0.5, what="API reachable through Caddy")


def object_gone(api: Api, url: str) -> bool:
    resp = api.http.get(url, headers={"Range": "bytes=0-0"})
    return resp.status_code in (403, 404)


def bookmarks_for(api: Api, book_id: str) -> list[dict[str, Any]]:
    return api.ok("GET", "/bookmarks", params={"book_id": book_id})
