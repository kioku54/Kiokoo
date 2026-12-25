"""Local dev server: ``POST /synth`` backed by the process engine (fake by default).

    uv run uvicorn server_local:app --port 8100

Set ``TTS_ENDPOINT_TOKEN`` to require ``Authorization: Bearer <token>``.
"""

from __future__ import annotations

import os

from app.core.logging import configure_logging
from app.tts.server import create_app
from handler import get_handler

configure_logging(json=os.environ.get("LOG_JSON", "0") == "1")

app = create_app(get_handler(), auth_token=os.environ.get("TTS_ENDPOINT_TOKEN") or None)
