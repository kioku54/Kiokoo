"""RunPod Serverless worker entry point.

RunPod calls ``runpod_handler(job)`` with ``job["input"]`` = the JSON ``SynthRequest`` sent by
``app.dispatch.client.RunPodClient``. Returning a dict with an ``error`` key makes RunPod mark
the job ``FAILED``; the client maps ``engine_mismatch:`` / ``invalid_request:`` errors to
``EndpointRejected`` and everything else to ``EndpointUnavailable``.

    python runpod_entry.py      # inside the GPU image (CMD)

``runpod`` is imported only in ``main`` so the handler can be tested without the SDK.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

import handler
from app.tts.protocol import INVALID_REQUEST, SynthRequest, SynthRequestError


def runpod_handler(job: dict[str, Any]) -> dict[str, Any]:
    try:
        request = SynthRequest.model_validate(job.get("input"))
    except ValidationError as exc:
        return {"error": f"{INVALID_REQUEST}: {exc.error_count()} validation errors"}
    try:
        return handler.get_handler().handle(request).model_dump(mode="json")
    except SynthRequestError as exc:
        return {"error": str(exc)}


def main() -> None:
    import runpod  # type: ignore[import-not-found]  # only in the GPU image

    handler.get_handler()  # load the model before taking the first job (counts as cold start)
    runpod.serverless.start({"handler": runpod_handler})


if __name__ == "__main__":
    main()
