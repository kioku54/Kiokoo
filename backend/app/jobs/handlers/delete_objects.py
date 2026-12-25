"""``delete_objects`` (G11): delete MinIO prefixes and single keys in the background.

Payload: ``{"prefixes": ["books/<id>/", ...], "keys": ["books/<id>/cover-ab12cd34.jpg"]}`` (at
least one of the two). Every prefix must be non-empty and end with ``/`` so ``books/1`` can
never match ``books/12...``; a key must not end with ``/``. Idempotent: deleting a missing
prefix or key is a no-op, so a re-run after a crash just finishes the remaining work.
"""

import asyncio

from app.core.logging import get_logger
from app.jobs import queue
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import JobKind

log = get_logger(__name__)


def _str_list(payload: dict[str, object], name: str) -> list[str]:
    value = payload.get(name, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise PermanentJobError(f"payload.{name} must be a list of strings")
    return [str(v) for v in value]


def parse_prefixes(payload: dict[str, object]) -> list[str]:
    prefixes = _str_list(payload, "prefixes")
    if not prefixes and not parse_keys(payload):
        raise PermanentJobError("payload.prefixes or payload.keys must be a non-empty list")
    for prefix in prefixes:
        if not prefix.strip("/") or not prefix.endswith("/"):
            raise PermanentJobError(f"invalid prefix {prefix!r}: must be non-empty and end in /")
    return prefixes


def parse_keys(payload: dict[str, object]) -> list[str]:
    keys = _str_list(payload, "keys")
    for key in keys:
        if not key.strip("/") or key.endswith("/"):
            raise PermanentJobError(f"invalid key {key!r}: must be non-empty, not end in /")
    return keys


@register(JobKind.DELETE_OBJECTS)
async def delete_objects(ctx: JobContext) -> None:
    prefixes = parse_prefixes(ctx.job.payload)
    keys = parse_keys(ctx.job.payload)
    if keys:
        await asyncio.to_thread(ctx.storage.delete_keys, keys)
        log.info("delete_objects.keys", job_id=ctx.job.id, keys=keys)
    for prefix in prefixes:
        if ctx.stopping:
            await queue.requeue_if_running(ctx.sessionmaker, ctx.job)  # next run finishes
            return
        deleted = await asyncio.to_thread(ctx.storage.delete_prefix, prefix)
        log.info("delete_objects.prefix", job_id=ctx.job.id, prefix=prefix, deleted=deleted)
