"""Render events over Postgres NOTIFY (architecture Part II §6).

Producers call :func:`notify` inside the transaction that writes the result, so the event is
delivered only if, and right after, that transaction commits (rollback -> no event). Payloads
carry ids and small numbers only: NOTIFY payloads are limited to 8000 bytes.

Consumers (the API's SSE fan-out, M1.10) iterate :func:`listen` on a dedicated connection.
NOTIFY does not persist events: after a reconnect, clients must reload full state
(``GET /processing``); :func:`listen` calls ``on_reconnect`` so the API can tell them.

Wire format (``render_events`` channel): ``{"type": "<EventType>", "data": {...}}``.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import psycopg
from psycopg import sql
from sqlalchemy import func as sa_func
from sqlalchemy import make_url, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.logging import get_logger

RENDER_EVENTS = "render_events"
JOB_EVENTS = "job_events"  # payload: the job kind; wakes idle workers
MAX_PAYLOAD_BYTES = 7900  # Postgres hard limit is 8000

log = get_logger(__name__)


class EventType(StrEnum):
    """The SSE event contract (gap G8)."""

    BOOK_READY_FOR_REVIEW = "book_ready_for_review"
    PROGRESS = "progress"
    CHAPTER_READY = "chapter_ready"
    ETA = "eta"
    BOOK_DONE = "book_done"
    BOOK_FAILED = "book_failed"
    # A chapter's synth job failed for good: {book_id, render_id, chapter_id, code, reason}; code
    # is a request error code such as quota_exceeded / auth_failed (app.tts.protocol).
    RENDER_FAILED = "render_failed"
    # A background resegment (after a lexicon edit) finished:
    # {book_id, chapters_changed, chapters_stale}.
    BOOK_RESEGMENTED = "book_resegmented"


@dataclass(frozen=True)
class Event:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> str:
        """Compact JSON; raises :class:`EventTooLarge` above :data:`MAX_PAYLOAD_BYTES`."""
        text = json.dumps(
            {"type": self.type.value, "data": self.data},
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,  # UUIDs, datetimes
        )
        size = len(text.encode())
        if size >= MAX_PAYLOAD_BYTES:
            raise EventTooLarge(f"{self.type} event is {size} bytes (limit {MAX_PAYLOAD_BYTES})")
        return text

    @classmethod
    def decode(cls, text: str) -> "Event":
        raw = json.loads(text)
        return cls(type=EventType(raw["type"]), data=raw.get("data") or {})


class EventTooLarge(ValueError):
    pass


async def notify(session: AsyncSession, event_type: EventType | str, data: dict[str, Any]) -> None:
    """Queue an event on ``render_events``; delivered when the caller's transaction commits.

    Raises ``ValueError`` for an unknown event type and :class:`EventTooLarge` when the
    encoded event is too big for NOTIFY.
    """
    await notify_event(session, Event(EventType(event_type), data))


async def notify_event(session: AsyncSession, event: Event) -> None:
    await pg_notify(session, RENDER_EVENTS, event.encode())


async def pg_notify(session: AsyncSession, channel: str, payload: str) -> None:
    await session.execute(select(sa_func.pg_notify(channel, payload)))


# ---- Listening --------------------------------------------------------------------------------


def to_conninfo(engine_or_url: AsyncEngine | str) -> str:
    """libpq connection string for psycopg from a SQLAlchemy engine or URL."""
    url = engine_or_url.url if isinstance(engine_or_url, AsyncEngine) else make_url(engine_or_url)
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


type ReconnectCallback = Callable[[], Awaitable[None] | None]


async def listen_channels(
    engine_or_url: AsyncEngine | str,
    channels: Sequence[str],
    *,
    on_connect: ReconnectCallback | None = None,
    health_check_s: float = 30.0,
    max_backoff_s: float = 30.0,
) -> AsyncIterator[tuple[str, str]]:
    """Yield ``(channel, payload)`` forever, reconnecting with backoff when the link drops.

    ``on_connect`` runs after every successful (re)connect and ``LISTEN``, including the
    first one; notifications sent while disconnected are lost. An idle connection is probed
    every ``health_check_s`` so a silently dead link is detected.
    """
    conninfo = to_conninfo(engine_or_url)
    backoff = 0.5
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(conninfo, autocommit=True) as conn:
                for channel in channels:
                    await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(channel)))
                backoff = 0.5
                if on_connect is not None:
                    result = on_connect()
                    if result is not None:
                        await result
                while True:
                    async for n in conn.notifies(timeout=health_check_s):
                        yield n.channel, n.payload
                    await conn.execute("SELECT 1")
        except psycopg.OperationalError as exc:
            log.warning("listen.disconnected", error=str(exc), retry_in_s=backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_backoff_s)


async def listen(
    engine_or_url: AsyncEngine | str,
    *,
    on_connect: ReconnectCallback | None = None,
    health_check_s: float = 30.0,
) -> AsyncIterator[Event]:
    """Yield render events as they are committed. Malformed payloads are logged and skipped."""
    async for _, payload in listen_channels(
        engine_or_url, [RENDER_EVENTS], on_connect=on_connect, health_check_s=health_check_s
    ):
        try:
            yield Event.decode(payload)
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("listen.bad_event", error=str(exc), payload=payload[:200])
