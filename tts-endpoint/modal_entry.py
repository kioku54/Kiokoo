"""Modal deployment stub: the same ``POST /synth`` app as ``server_local``, on a Modal GPU.

    modal deploy modal_entry.py

The class loads the engine once per container (``@modal.enter``) and serves
``app.tts.server.create_app`` as an ASGI web endpoint; ``app.dispatch.client.ModalClient``
calls ``{url}/synth`` with ``Authorization: Bearer <TTS_ENDPOINT_TOKEN>``.

``modal`` is imported only when available, so this module imports cleanly in tests.

TODO(M0 gate): image with the chosen model baked in, GPU type, scaledown window, budget.
"""

from __future__ import annotations

import os
from typing import Any

GPU = os.environ.get("MODAL_GPU", "L4")  # TODO(M0): GPU type from the benchmark
MAX_CONTAINERS = 2  # bounds cost (architecture Part II §4)
REQUEST_TIMEOUT_S = 600
SCALEDOWN_WINDOW_S = 120  # keep warm between batches of the same book


def build_app() -> Any:
    import modal  # type: ignore[import-not-found]

    image = (
        modal.Image.debian_slim(python_version="3.12").apt_install("libsndfile1")
        # TODO(M0): install backend/ + the model adapter and bake the weights into the image.
    )
    app = modal.App("kioku-tts", image=image)

    @app.cls(
        gpu=GPU,
        timeout=REQUEST_TIMEOUT_S,
        max_containers=MAX_CONTAINERS,
        scaledown_window=SCALEDOWN_WINDOW_S,
        secrets=[modal.Secret.from_name("kioku-tts")],  # provides TTS_ENDPOINT_TOKEN
    )
    class Endpoint:
        @modal.enter()
        def load(self) -> None:
            from handler import get_handler

            self.handler = get_handler()

        @modal.asgi_app()
        def web(self) -> Any:
            from app.tts.server import create_app

            return create_app(self.handler, auth_token=os.environ["TTS_ENDPOINT_TOKEN"])

    return app


try:
    import modal as _modal  # type: ignore[import-not-found]  # noqa: F401
except ImportError:  # tests and local dev: no Modal SDK
    app = None
else:
    app = build_app()
