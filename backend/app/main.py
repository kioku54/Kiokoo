"""FastAPI application factory.

Run with: ``uvicorn app.main:app`` (module-level ``app``) or ``--factory app.main:create_app``.
"""

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.errors import install_error_handlers
from app.api.middleware import RequestIdMiddleware
from app.api.routers import (
    auth,
    bookmarks,
    books,
    chapter_text,
    devices,
    events,
    lexicon,
    processing,
    processing_status,
    progress,
    renders,
    voices,
)
from app.api.routers import settings as settings_routes
from app.core.config import get_settings
from app.core.logging import configure_logging

API_PREFIX = "/api/v1"


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(json=settings.environment != "dev")

    # Interactive docs and the schema stay off in production (Caddy blocks them as well); the
    # Dart client is generated from a dev instance.
    public_docs = settings.environment != "prod"
    app = FastAPI(
        title="Kioku",
        version="0.1.0",
        docs_url="/docs" if public_docs else None,
        redoc_url="/redoc" if public_docs else None,
        openapi_url="/openapi.json" if public_docs else None,
    )
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # Feature routers are mounted under API_PREFIX. Every route sets an explicit, stable
    # operation_id (`<tag>_<action>`): the Dart client is generated from it.
    for router in (
        auth.router,
        devices.router,
        books.router,
        renders.router,
        processing.router,
        voices.router,
        progress.router,
        bookmarks.router,
        chapter_text.router,
        lexicon.router,
        settings_routes.router,
        events.router,
        processing_status.router,
    ):
        app.include_router(router, prefix=API_PREFIX)

    return app


app = create_app()
