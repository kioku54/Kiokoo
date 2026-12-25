"""``send_push`` handler against Postgres, with a fake push sender."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.settings_store import NotificationPrefs, put_notification_prefs
from app.jobs.handlers.send_push import send_push
from app.jobs.registry import load_handlers
from app.models import Device, JobKind, JobStatus, User
from app.push.fcm import Notification, SendResult, override_push_sender
from tests.factories import BookRefs, make_book

from .helpers import add_job, get_job, wait_until
from .test_worker import running_worker

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]


@dataclass
class Sent:
    token: str
    data: dict[str, str]
    notification: Notification | None


@dataclass
class FakeSender:
    results: dict[str, SendResult] = field(default_factory=dict)  # by token, default ok
    sent: list[Sent] = field(default_factory=list)

    async def send(
        self, token: str, *, data: Mapping[str, str], notification: Notification | None
    ) -> SendResult:
        self.sent.append(Sent(token, dict(data), notification))
        return self.results.get(token, SendResult(ok=True))


async def _device(
    sm: SM, user_id: uuid.UUID, token: str | None, *, revoked: bool = False
) -> uuid.UUID:
    async with session_scope(sm) as s:
        device = Device(
            user_id=user_id,
            name="phone",
            refresh_hash=uuid.uuid4().hex,
            refresh_expires_at=datetime.now(UTC) + timedelta(days=30),
            push_token=token,
            revoked_at=datetime.now(UTC) if revoked else None,
        )
        s.add(device)
        await s.flush()
        return device.id


async def _user(sm: SM) -> uuid.UUID:
    async with session_scope(sm) as s:
        user = User(username=f"u{uuid.uuid4().hex[:6]}", password_hash="x")
        s.add(user)
        await s.flush()
        return user.id


async def _book(sm: SM) -> BookRefs:
    refs = await make_book(sm, chapters=[["Chương một", "a"], ["Chương hai", "b"]])
    assert refs.render_id is not None
    return refs


def _payload(refs: BookRefs, idx: int, milestone: str | None) -> dict[str, Any]:
    return {
        "book_id": str(refs.book_id),
        "render_id": str(refs.render_id),
        "chapter_id": str(refs.chapter_ids[idx]),
        "chapter_idx": idx,
        "milestone": milestone,
    }


async def _run(sm: SM, sender: FakeSender, payload: dict[str, Any], **worker_settings: Any) -> int:
    with override_push_sender(sender):
        async with running_worker(sm, {JobKind.SEND_PUSH: send_push}, **worker_settings):
            job_id = await add_job(sm, JobKind.SEND_PUSH, payload=payload)

            async def finished() -> bool:
                return (await get_job(sm, job_id)).status in (JobStatus.DONE, JobStatus.FAILED)

            await wait_until(finished)
    return job_id


async def _token(sm: SM, device_id: uuid.UUID) -> str | None:
    async with sm() as s:
        return await s.scalar(select(Device.push_token).where(Device.id == device_id))


def test_registered() -> None:
    assert load_handlers()[JobKind.SEND_PUSH] is send_push


async def test_sends_to_active_devices_with_tokens(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    user = await _user(sm)
    await _device(sm, user, "tok-a-1234567890")
    await _device(sm, user, "tok-b-1234567890")
    await _device(sm, user, None)
    await _device(sm, user, "tok-revoked-12345", revoked=True)
    sender = FakeSender()

    job_id = await _run(sm, sender, _payload(refs, 0, "first_chapter"))

    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    assert sorted(s.token for s in sender.sent) == ["tok-a-1234567890", "tok-b-1234567890"]
    sent = sender.sent[0]
    assert sent.data == {
        "type": "chapter_ready",
        "book_id": str(refs.book_id),
        "render_id": str(refs.render_id),
        "chapter_id": str(refs.chapter_ids[0]),
        "chapter_idx": "0",
    }
    assert sent.notification == Notification(
        "Đã có thể nghe", "Sách thử: chương 1 đã sẵn sàng", f"book-{refs.book_id}"
    )


async def test_prefs_decide_visible_notification(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    await _device(sm, await _user(sm), "tok-a-1234567890")

    # Default (milestones): a plain chapter is data only.
    sender = FakeSender()
    await _run(sm, sender, _payload(refs, 1, None))
    (sent,) = sender.sent
    assert sent.notification is None and sent.data["type"] == "chapter_ready"

    async with session_scope(sm) as s:
        await put_notification_prefs(s, NotificationPrefs(mode="every_chapter", hide_titles=True))
    sender = FakeSender()
    await _run(sm, sender, _payload(refs, 1, None))
    (sent,) = sender.sent
    assert sent.notification is not None
    assert (sent.notification.title, sent.notification.body) == (
        "Chương mới",
        "Sách của bạn: chương 2",
    )

    async with session_scope(sm) as s:
        await put_notification_prefs(s, NotificationPrefs(mode="off"))
    sender = FakeSender()
    await _run(sm, sender, _payload(refs, 1, "book_done"))
    (sent,) = sender.sent
    assert sent.notification is None and sent.data["type"] == "book_done"


async def test_invalid_token_is_cleared(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    user = await _user(sm)
    bad = await _device(sm, user, "tok-bad-1234567890")
    good = await _device(sm, user, "tok-good-123456789")
    sender = FakeSender(results={"tok-bad-1234567890": SendResult(False, True, "Unregistered")})

    job_id = await _run(sm, sender, _payload(refs, 0, None))

    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    assert await _token(sm, bad) is None
    assert await _token(sm, good) == "tok-good-123456789"


async def test_transient_error_retries_the_job(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    device = await _device(sm, await _user(sm), "tok-a-1234567890")
    sender = FakeSender(results={"tok-a-1234567890": SendResult(False, False, "UnavailableError")})

    job_id = await _run(sm, sender, _payload(refs, 0, None))

    job = await get_job(sm, job_id)
    assert job.status is JobStatus.FAILED and job.attempts == 3
    assert job.last_error is not None and job.last_error.startswith("PushDeliveryError")
    assert "tok-a-1234567890" not in job.last_error  # tokens truncated
    assert len(sender.sent) == 3
    assert await _token(sm, device) == "tok-a-1234567890"  # kept


async def test_transient_error_then_success(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    await _device(sm, await _user(sm), "tok-a-1234567890")
    sender = FakeSender(results={"tok-a-1234567890": SendResult(False, False, "UnavailableError")})

    calls = 0
    original = sender.send

    async def flaky(token: str, **kwargs: Any) -> SendResult:
        nonlocal calls
        calls += 1
        if calls == 2:
            sender.results.clear()
        return await original(token, **kwargs)

    sender.send = flaky  # type: ignore[method-assign]
    job_id = await _run(sm, sender, _payload(refs, 0, None))

    job = await get_job(sm, job_id)
    assert job.status is JobStatus.DONE and job.attempts == 1  # one failed attempt recorded
    assert calls == 2


async def test_missing_chapter_is_skipped(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await _book(sm)
    await _device(sm, await _user(sm), "tok-a-1234567890")
    payload = _payload(refs, 0, None) | {"chapter_id": str(uuid.uuid4())}
    sender = FakeSender()

    job_id = await _run(sm, sender, payload)

    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    assert sender.sent == []


async def test_invalid_payload_fails_permanently(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    sender = FakeSender()
    job_id = await _run(sm, sender, {"render_id": "nope", "chapter_id": "x"})
    job = await get_job(sm, job_id)
    assert job.status is JobStatus.FAILED and job.attempts == 1
    assert job.last_error is not None and "invalid send_push payload" in job.last_error
