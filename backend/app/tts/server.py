"""HTTP face of the TTS endpoint: ``POST /synth`` (SynthRequest → SynthResponse).

Served by ``tts-endpoint/server_local.py`` for local development (fake engine) and reusable
as the ASGI app of an HTTP-based serverless platform (Modal web endpoint). Status codes:

* 200: processed; per-item failures are in ``results``;
* 401: missing or wrong bearer token (only when ``auth_token`` is set);
* 409: request-level error that resending will not fix (e.g. ``engine_mismatch``);
* 422: malformed request body;
* 503: request-level error worth retrying (e.g. ``voice_unavailable``).

The route is a plain ``def``: FastAPI runs it in a worker thread, so blocking synthesis does
not stall the event loop; ``SynthHandler`` serializes batches on the engine.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from app.tts.handler import SynthHandler
from app.tts.protocol import SynthRequest, SynthRequestError, SynthResponse


def create_app(handler: SynthHandler, *, auth_token: str | None = None) -> FastAPI:
    app = FastAPI(title="Kioku TTS endpoint", docs_url=None, redoc_url=None)

    def check_auth(authorization: str | None) -> None:
        if auth_token is None:
            return
        expected = f"Bearer {auth_token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        engine = handler.engine
        return {"status": "ok", "engine": engine.name, "engine_version": engine.version}

    @app.post("/synth", response_model=SynthResponse)
    def synth(
        request: SynthRequest,
        authorization: Annotated[str | None, Header()] = None,
    ) -> SynthResponse | JSONResponse:
        check_auth(authorization)
        try:
            return handler.handle(request)
        except SynthRequestError as exc:
            return JSONResponse(
                status_code=503 if exc.retryable else 409,
                content={"error": exc.code, "detail": exc.message, "retryable": exc.retryable},
            )

    return app
