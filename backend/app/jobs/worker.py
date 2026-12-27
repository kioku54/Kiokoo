"""Worker runtime: ``python -m app.jobs.worker --role worker|dispatcher [--concurrency N]``.

One image, two roles (architecture §7):

* ``worker``: ``parse_book``, ``assemble_chapter``, ``send_push``, ``delete_objects``,
  ``resegment_book``, plus the periodic tasks of :mod:`app.jobs.scheduler` (reaper, upload
  cleanup, orphan sweep, queue gauges).
* ``dispatcher``: ``synth_chapter``, ``voice_preview`` (sent to the serverless GPU endpoint).

Each of the N slots loops: claim -> run the handler (heartbeat every 30 s in the background)
-> on exception :func:`queue.fail`, then the kind's ``on_final_failure`` hook if the job ended
in ``failed``. When idle it polls with backoff (0.5 s -> 5 s) and also
wakes on ``NOTIFY job_events``.

Shutdown (SIGTERM/SIGINT): stop claiming, set ``ctx.shutdown`` so handlers stop after their
current step, wait up to ``worker_shutdown_grace_s``, then cancel the remaining handlers and
put their jobs back to ``queued`` (no attempt counted) so they restart right away. If even that
fails (database down), the job stays ``running`` and the reaper requeues it after 2 minutes.
"""

import argparse
import asyncio
import contextlib
import os
import signal
import socket
import time
from collections.abc import Mapping, Sequence
from enum import StrEnum

import structlog
from prometheus_client import start_http_server
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.events import JOB_EVENTS, listen_channels
from app.core.logging import configure_logging, get_logger
from app.core.storage import Storage
from app.jobs import queue
from app.jobs.metrics import JOB_DURATION
from app.jobs.registry import (
    FINAL_FAILURE_HOOKS,
    HANDLERS,
    FinalFailureHook,
    Handler,
    JobContext,
    load_handlers,
    register,
)
from app.jobs.scheduler import PeriodicTask, TaskDeps, default_tasks, run_periodic
from app.models import Job, JobKind, JobStatus

__all__ = ["ROLE_KINDS", "Role", "Worker", "main", "register"]

log = get_logger(__name__)

REQUEUE_TIMEOUT_S = 5.0


class Role(StrEnum):
    WORKER = "worker"
    DISPATCHER = "dispatcher"


ROLE_KINDS: Mapping[Role, tuple[JobKind, ...]] = {
    Role.WORKER: (
        JobKind.PARSE_BOOK,
        JobKind.ASSEMBLE_CHAPTER,
        JobKind.SEND_PUSH,
        JobKind.DELETE_OBJECTS,
        JobKind.RESEGMENT_BOOK,
    ),
    Role.DISPATCHER: (JobKind.SYNTH_CHAPTER, JobKind.VOICE_PREVIEW),
}


class MissingHandler(queue.PermanentJobError):
    pass


class Worker:
    def __init__(
        self,
        *,
        kinds: Sequence[JobKind],
        sessionmaker: async_sessionmaker[AsyncSession],
        storage: Storage,
        settings: Settings,
        concurrency: int = 1,
        handlers: Mapping[JobKind, Handler] | None = None,
        on_final_failure: Mapping[JobKind, FinalFailureHook] | None = None,
        periodic_tasks: Sequence[PeriodicTask] = (),
        listen: AsyncEngine | str | None = None,
        name: str | None = None,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self.kinds = tuple(kinds)
        self.sessionmaker = sessionmaker
        self.storage = storage
        self.settings = settings
        self.concurrency = concurrency
        self.handlers = HANDLERS if handlers is None else handlers
        self.on_final_failure = (
            FINAL_FAILURE_HOOKS if on_final_failure is None else on_final_failure
        )
        self.periodic_tasks = periodic_tasks
        self.listen = listen
        self.name = name or f"{socket.gethostname()}:{os.getpid()}"
        self.shutdown = asyncio.Event()
        self._wakeup = asyncio.Event()

    def stop(self) -> None:
        """Request a graceful shutdown (safe to call from a signal handler)."""
        if not self.shutdown.is_set():
            log.info("worker.stopping", worker=self.name)
        self.shutdown.set()
        self._wakeup.set()

    async def run(self) -> None:
        log.info("worker.started", worker=self.name, kinds=list(self.kinds), slots=self.concurrency)
        slots = [
            asyncio.create_task(self._slot(f"{self.name}/{i}"), name=f"slot-{i}")
            for i in range(self.concurrency)
        ]
        background: list[asyncio.Task[None]] = []
        if self.listen is not None:
            background.append(asyncio.create_task(self._listen(self.listen), name="listen"))
        if self.periodic_tasks:
            deps = TaskDeps(storage=self.storage, settings=self.settings)
            background.append(
                asyncio.create_task(
                    run_periodic(self.sessionmaker, self.periodic_tasks, deps, self.shutdown),
                    name="periodic",
                )
            )
        try:
            await self.shutdown.wait()
            _, pending = await asyncio.wait(slots, timeout=self.settings.worker_shutdown_grace_s)
            for task in pending:
                task.cancel()
            await asyncio.gather(*slots, return_exceptions=True)
        finally:
            for task in [*slots, *background]:
                task.cancel()
            await asyncio.gather(*slots, *background, return_exceptions=True)
            log.info("worker.stopped", worker=self.name)

    # ---- slots ---------------------------------------------------------------------------

    async def _slot(self, slot_id: str) -> None:
        idle = self.settings.worker_idle_poll_min_s
        while not self.shutdown.is_set():
            try:
                job = await queue.claim(self.sessionmaker, self.kinds, slot_id)
            except Exception:
                log.exception("worker.claim_failed", slot=slot_id)
                job = None
            if job is None:
                await self._idle(idle)
                idle = min(idle * 2, self.settings.worker_idle_poll_max_s)
                continue
            idle = self.settings.worker_idle_poll_min_s
            try:
                await self._run_job(job)
            except Exception:  # bookkeeping failed (database down?): the reaper recovers
                log.exception("worker.run_job_failed", slot=slot_id, job_id=job.id)

    async def _idle(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wakeup.wait(), timeout=seconds)
        if not self.shutdown.is_set():
            self._wakeup.clear()

    async def _run_job(self, job: Job) -> None:
        ctx = JobContext(
            job=job,
            sessionmaker=self.sessionmaker,
            storage=self.storage,
            settings=self.settings,
            shutdown=self.shutdown,
        )
        handler = self.handlers.get(job.kind)
        heartbeats = asyncio.create_task(self._heartbeat_loop(ctx))
        started = time.monotonic()
        with structlog.contextvars.bound_contextvars(job_id=job.id, kind=job.kind.value):
            try:
                if handler is None:
                    raise MissingHandler(f"no handler registered for job kind {job.kind}")
                await handler(ctx)
            except asyncio.CancelledError:
                # Grace period over: hand the job back so it restarts without waiting for
                # the reaper. Its handler's open transaction has been rolled back.
                await self._requeue_after_cancel(job)
                raise
            except Exception as exc:
                log.exception("job.error")
                await self._fail(job, exc)
            else:
                if await queue.finish_if_running(self.sessionmaker, job):
                    log.info("job.done")
            finally:
                heartbeats.cancel()
                JOB_DURATION.labels(job.kind.value).observe(time.monotonic() - started)

    async def _fail(self, job: Job, exc: Exception) -> None:
        try:
            status = await queue.fail(
                self.sessionmaker,
                job,
                exc,
                max_attempts=self.settings.job_max_attempts,
                backoff_base_s=self.settings.job_backoff_base_s,
                permanent=isinstance(exc, queue.PermanentJobError),
            )
        except Exception:
            log.exception("job.fail_not_recorded")  # the reaper will requeue it
            return
        hook = self.on_final_failure.get(job.kind)
        if status is JobStatus.FAILED and hook is not None:
            try:
                await hook(job, self.sessionmaker, exc)
            except Exception:
                log.exception("job.final_failure_hook_failed")

    async def _requeue_after_cancel(self, job: Job) -> None:
        try:
            requeued = await asyncio.wait_for(
                queue.requeue_if_running(self.sessionmaker, job), REQUEUE_TIMEOUT_S
            )
            log.warning("job.interrupted", requeued=requeued)
        except Exception:
            log.exception("job.interrupted_left_for_reaper")

    async def _heartbeat_loop(self, ctx: JobContext) -> None:
        while True:
            await asyncio.sleep(self.settings.job_heartbeat_interval_s)
            try:
                if not await ctx.heartbeat():
                    log.warning("job.lease_lost", job_id=ctx.job.id)
                    return
            except Exception:
                log.exception("job.heartbeat_failed", job_id=ctx.job.id)

    # ---- wakeups -------------------------------------------------------------------------

    async def _listen(self, url: AsyncEngine | str) -> None:
        kinds = {kind.value for kind in self.kinds} | {queue.WAKE_ALL}
        async for _, payload in listen_channels(url, [JOB_EVENTS], on_connect=self._wakeup.set):
            if payload in kinds:
                self._wakeup.set()


# ---- CLI --------------------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.jobs.worker")
    parser.add_argument("--role", type=Role, choices=list(Role), required=True)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--metrics-port", type=int, default=None, help="0 disables /metrics")
    return parser.parse_args(argv)


async def _amain(args: argparse.Namespace, settings: Settings) -> None:
    from app.core.db import get_engine, get_sessionmaker
    from app.core.storage import get_storage

    load_handlers()
    role: Role = args.role
    worker = Worker(
        kinds=ROLE_KINDS[role],
        sessionmaker=get_sessionmaker(),
        storage=get_storage(),
        settings=settings,
        concurrency=args.concurrency,
        periodic_tasks=default_tasks(settings) if role is Role.WORKER else (),
        listen=settings.database_url,
        name=f"{role}@{socket.gethostname()}:{os.getpid()}",
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.stop)
    try:
        await worker.run()
    finally:
        await get_engine().dispose()


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    settings = get_settings()
    configure_logging(json=settings.environment != "dev")
    port = settings.worker_metrics_port if args.metrics_port is None else args.metrics_port
    if port:
        start_http_server(port)
    asyncio.run(_amain(args, settings))


if __name__ == "__main__":
    main()
