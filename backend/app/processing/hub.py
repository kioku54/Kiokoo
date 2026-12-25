"""In-process fan-out of render events to SSE clients (architecture Part II §5-§6).

One :class:`EventHub` per API process holds one dedicated ``LISTEN render_events`` connection
(:func:`app.core.events.listen`, reconnecting) and copies every committed event into a bounded
per-client :class:`Subscriber` queue. Each message gets an ``id`` increasing per process.

Delivery rules for slow clients: when a client's queue is full, its oldest ``progress`` event is
dropped (then its oldest ``eta``); ``chapter_ready``, ``book_*`` and ``resync`` are never
dropped. If the queue holds only such events, it is replaced by a single ``resync``.

``eta`` events are computed here, not forwarded: after ``chapter_ready``, ``book_*``,
``progress``, an ``eta`` *trigger* NOTIFY (any producer may send one when it changes the queue
order) and every ``eta_poll_interval_s`` while clients are connected (the Processing actions
-- prioritize, pause/resume, cancel -- send no event), the hub recomputes the Processing view at
most once every ``eta_event_min_interval_s`` and emits ``eta`` for a book only when its ETA
moved by more than 10 % / 5 minutes or its queue position changed (anti-jitter, Part II §5).

``resync`` (client-only, not a NOTIFY type) is sent after the LISTEN connection was re-opened:
events may have been lost, so clients must reload ``GET /processing``.
"""

import asyncio
import contextlib
import itertools
import json
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.events import Event, EventType, listen
from app.core.logging import get_logger
from app.eta.estimate import EtaSnapshot, eta_changed
from app.processing.schemas import ProcessingBook
from app.processing.status import processing_list

log = get_logger(__name__)

RESYNC = "resync"  # 7th, client-only event: reload GET /processing
_DROP_ORDER = (EventType.PROGRESS.value, EventType.ETA.value)  # dropped first when full


@dataclass(frozen=True)
class SseMessage:
    id: int
    event: str
    data: dict[str, Any]

    def encode(self) -> str:
        payload = json.dumps(self.data, separators=(",", ":"), ensure_ascii=False, default=str)
        return f"id: {self.id}\nevent: {self.event}\ndata: {payload}\n\n"


class Subscriber:
    """Bounded queue of one SSE client."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = max(1, maxsize)
        self._items: deque[SseMessage] = deque()
        self._wakeup = asyncio.Event()
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._items)

    def offer(self, msg: SseMessage) -> bool:
        """Queue ``msg``, dropping the oldest droppable event if full. False if nothing could
        be dropped (the queue holds only must-deliver events)."""
        if len(self._items) >= self.maxsize and not self._drop_one():
            return False
        self._items.append(msg)
        self._wakeup.set()
        return True

    def reset(self, msg: SseMessage) -> None:
        """Replace everything queued by ``msg`` (a ``resync``)."""
        self.dropped += len(self._items)
        self._items.clear()
        self._items.append(msg)
        self._wakeup.set()

    def _drop_one(self) -> bool:
        for kind in _DROP_ORDER:
            for i, queued in enumerate(self._items):
                if queued.event == kind:
                    del self._items[i]
                    self.dropped += 1
                    return True
        return False

    async def get(self, timeout: float) -> SseMessage | None:  # noqa: ASYNC109
        """Next message, or None after ``timeout`` seconds without one (heartbeat time)."""
        if not self._items:
            self._wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), timeout)
        return self._items.popleft() if self._items else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class EventHub:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        listen_target: AsyncEngine | str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.sessionmaker = sessionmaker
        bind = sessionmaker.kw.get("bind")
        target = listen_target or bind
        if not isinstance(target, AsyncEngine | str):
            raise ValueError("EventHub needs an AsyncEngine or a database URL to LISTEN on")
        self.listen_target: AsyncEngine | str = target
        self.clock = clock
        self._ids = itertools.count(1)
        self._subscribers: set[Subscriber] = set()
        self._listen_task: asyncio.Task[None] | None = None
        self._tick_task: asyncio.Task[None] | None = None
        self.connected = asyncio.Event()
        self.connects = 0
        # Server-side `eta` events.
        self._eta_task: asyncio.Task[None] | None = None
        self._eta_dirty = False
        self._eta_last_run = float("-inf")
        self._shown: dict[uuid.UUID, EtaSnapshot] = {}
        self._positions: dict[uuid.UUID, int | None] = {}

    # ---- lifecycle -------------------------------------------------------------------------

    async def start(self) -> None:
        if self._listen_task is None:
            self._listen_task = asyncio.create_task(self._listen_loop(), name="event-hub-listen")
            self._tick_task = asyncio.create_task(self._tick_loop(), name="event-hub-tick")

    async def stop(self) -> None:
        for task in (self._listen_task, self._tick_task, self._eta_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._listen_task = self._tick_task = self._eta_task = None

    async def _tick_loop(self) -> None:
        """Queue-order changes from the Processing actions send no NOTIFY: poll for them."""
        while True:
            await asyncio.sleep(max(0.1, self.settings.eta_poll_interval_s))
            self.request_eta()

    async def _listen_loop(self) -> None:
        def on_connect() -> None:
            self.connects += 1
            if self.connects > 1:  # events sent while disconnected are lost
                log.info("event_hub.relistened", connects=self.connects)
                self.publish(RESYNC, {"reason": "reconnected"})
            self.connected.set()

        try:
            async for event in listen(self.listen_target, on_connect=on_connect):
                self.dispatch(event)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - listen() only returns on cancellation
            log.exception("event_hub.listen_failed")

    # ---- fan-out ---------------------------------------------------------------------------

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> Subscriber:
        sub = Subscriber(self.settings.sse_client_queue_size)
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        self._subscribers.discard(sub)
        if not self._subscribers:  # nobody watches: forget what was shown
            self._shown.clear()
            self._positions.clear()

    def message(self, event: str, data: dict[str, Any]) -> SseMessage:
        return SseMessage(next(self._ids), event, data)

    def publish(self, event: str, data: dict[str, Any]) -> SseMessage:
        msg = self.message(event, data)
        for sub in list(self._subscribers):
            if not sub.offer(msg):
                log.warning("event_hub.client_overflow", queued=len(sub))
                sub.reset(self.message(RESYNC, {"reason": "overflow"}))
        return msg

    def dispatch(self, event: Event) -> None:
        """Handle one committed render event."""
        if event.type is EventType.ETA:
            # A queue-order trigger from an action: the hub computes the real `eta` events.
            self.request_eta()
            return
        self.publish(event.type.value, event.data)
        self.request_eta()

    # ---- eta events ------------------------------------------------------------------------

    def request_eta(self) -> None:
        """Recompute ETAs soon: right away if the last run is older than the minimum
        interval, otherwise once at the end of it (later requests are coalesced)."""
        if not self._subscribers:
            return
        self._eta_dirty = True
        if self._eta_task is None or self._eta_task.done():
            self._eta_task = asyncio.create_task(self._eta_worker(), name="event-hub-eta")

    async def _eta_worker(self) -> None:
        while self._eta_dirty and self._subscribers:
            wait = self._eta_last_run + self.settings.eta_event_min_interval_s - self.clock()
            if wait > 0:
                await asyncio.sleep(wait)
            self._eta_dirty = False
            self._eta_last_run = self.clock()
            try:
                await self.recompute_eta()
            except Exception:
                log.exception("event_hub.eta_failed")

    async def recompute_eta(self) -> list[SseMessage]:
        """Emit ``eta`` for books whose ETA moved enough or whose queue position changed."""
        async with self.sessionmaker() as session:
            view = await processing_list(session, self.settings)
        sent: list[SseMessage] = []
        seen: set[uuid.UUID] = set()
        for book in view.books:
            seen.add(book.book_id)
            snap = EtaSnapshot(book.eta_first_listen, book.eta_done)
            moved_in_queue = self._positions.get(book.book_id, -1) != book.queue_position
            if moved_in_queue or eta_changed(
                self._shown.get(book.book_id), snap, view.generated_at
            ):
                self._shown[book.book_id] = snap
                self._positions[book.book_id] = book.queue_position
                sent.append(self.publish(EventType.ETA.value, eta_payload(book)))
        for gone in set(self._shown) - seen:
            self._shown.pop(gone, None)
            self._positions.pop(gone, None)
        return sent


def eta_payload(book: ProcessingBook) -> dict[str, Any]:
    return {
        "book_id": str(book.book_id),
        "eta_first_listen": _iso(book.eta_first_listen),
        "eta_done": _iso(book.eta_done),
        "eta_remaining_s": book.eta_remaining_s,
        "queue_position": book.queue_position,
        "eta_rough": book.eta_rough,
        "waiting_for_gpu": book.waiting_for_gpu,
    }
