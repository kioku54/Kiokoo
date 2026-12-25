"""``delete_objects`` (G11): delete MinIO prefixes in the background.

Payload: ``{"prefixes": ["books/<id>/", ...]}``. Every prefix must be non-empty and end with
``/`` so ``books/1`` can never match ``books/12...``. Idempotent: deleting a missing prefix is
a no-op, so a re-run after a crash just finishes the remaining prefixes.
"""

import asyncio

from app.core.logging import get_logger
from app.jobs import queue
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import JobKind

log = get_logger(__name__)


def parse_prefixes(payload: dict[str, object]) -> list[str]:
    prefixes = payload.get("prefixes")
    if not isinstance(prefixes, list) or not prefixes:
        raise PermanentJobError("payload.prefixes must be a non-empty list")
    for prefix in prefixes:
        if not isinstance(prefix, str) or not prefix.strip("/") or not prefix.endswith("/"):
            raise PermanentJobError(f"invalid prefix {prefix!r}: must be non-empty and end in /")
    return prefixes


@register(JobKind.DELETE_OBJECTS)
async def delete_objects(ctx: JobContext) -> None:
    for prefix in parse_prefixes(ctx.job.payload):
        if ctx.stopping:
            await queue.requeue_if_running(ctx.sessionmaker, ctx.job)  # next run finishes
            return
        deleted = await asyncio.to_thread(ctx.storage.delete_prefix, prefix)
        log.info("delete_objects.prefix", job_id=ctx.job.id, prefix=prefix, deleted=deleted)
