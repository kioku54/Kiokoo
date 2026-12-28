"""FastAPI application factory.

Run with: ``uvicorn app.main:app`` (module-level ``app``) or ``--factory app.main:create_app``.
"""

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.errors import install_error_handlers
from app.api.middleware import HEADER as REQUEST_ID_HEADER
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
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger

API_PREFIX = "/api/v1"

log = get_logger(__name__)


def _install_dev_cors(app: FastAPI, settings: Settings) -> None:
    """CORS for a browser-hosted dev client (Flutter web); never in test or prod."""
    if not settings.cors_allow_origins:
        return
    if settings.environment != "dev":
        log.warning(
            "cors_ignored_outside_dev",
            environment=settings.environment,
            origins=settings.cors_allow_origins,
        )
        return
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allow_origins,
        # Bearer tokens travel in the Authorization header, never in cookies.
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Accept", REQUEST_ID_HEADER],
        expose_headers=["Retry-After", REQUEST_ID_HEADER],
        max_age=600,
    )
    log.info("cors_enabled", origins=settings.cors_allow_origins)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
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
    # Added last, so outermost: preflights are answered before anything else runs.
    _install_dev_cors(app, settings)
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
