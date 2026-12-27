"""``GET /events``: Server-Sent Events for the Processing screen (Part II §6).

Wire format (``text/event-stream``), one message per committed event::

    id: 42
    event: chapter_ready
    data: {"book_id": "...", "render_id": "...", "chapter_id": "...", ...}

plus ``: ping`` comment lines every ``sse_heartbeat_s`` seconds. ``id`` increases per API
process; NOTIFY keeps no history, so ``Last-Event-ID`` is ignored: after every (re)connect
and after a ``resync`` event the client reloads ``GET /processing``.

The router's lifespan starts the process-wide :class:`~app.processing.hub.EventHub` (one
``LISTEN`` connection). Settings and the session factory honour ``app.dependency_overrides``
so tests can point the hub at their database.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.api.errors import ApiError, error_responses
from app.auth.deps import current_device
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.models import Device
from app.processing.hub import EventHub

log = get_logger(__name__)

_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login")


def _resolve(app: FastAPI, dependency: Callable[[], Any]) -> Any:
    override = app.dependency_overrides.get(dependency)
    return (override or dependency)()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = _resolve(app, get_settings)
    sessionmaker: async_sessionmaker[AsyncSession] = _resolve(app, get_session_factory)
    hub = EventHub(settings, sessionmaker)
    await hub.start()
    app.state.event_hub = hub
    try:
        yield
    finally:
        await hub.stop()
        app.state.event_hub = None


router = APIRouter(tags=["events"], lifespan=lifespan)


async def sse_device(
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    settings: Annotated[Settings, Depends(get_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Device:
    """``CurrentDevice`` with its own short session: a request-scoped session would hold a
    pooled connection for the whole life of the stream."""
    async with factory() as session:
        return await current_device(session, settings, credentials)


SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",  # Caddy/nginx: never buffer (Caddy also needs flush_interval -1)
    "Connection": "keep-alive",
}


@router.get(
    "/events",
    operation_id="events_stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
            "description": "Event stream: progress, chapter_ready, eta, book_ready_for_review, "
            "book_done, book_failed, render_failed, resync",
        },
        **error_responses(401, 503),
    },
)
async def stream_events(
    request: Request, _: Annotated[Device, Depends(sse_device)]
) -> StreamingResponse:
    """Live updates while the Processing screen (or a book's details) is open."""
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)
    if hub is None:
        raise ApiError(503, "events_unavailable", "event stream is not running")
    heartbeat_s = hub.settings.sse_heartbeat_s

    async def stream() -> AsyncIterator[str]:
        sub = hub.subscribe()
        try:
            # Reconnect delay hint, and flushes the headers right away.
            yield "retry: 3000\n\n"
            while True:
                msg = await sub.get(heartbeat_s)
                yield ": ping\n\n" if msg is None else msg.encode()
        finally:
            hub.unsubscribe(sub)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
