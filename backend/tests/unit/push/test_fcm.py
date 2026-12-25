"""FcmSender with ``firebase_admin`` mocked (no network): messages, error mapping, lazy init."""

from pathlib import Path
from typing import Any

import pytest
from firebase_admin import exceptions, messaging

from app.core.config import Settings
from app.push import fcm
from app.push.fcm import (
    FcmSender,
    NoopSender,
    Notification,
    SendResult,
    build_message,
    get_push_sender,
    override_push_sender,
    short_token,
)

TOKEN = "fcm-token-abcdefghijklmnopqrstuvwxyz"
DATA = {"type": "chapter_ready", "chapter_id": "c"}
NOTE = Notification("Đã có thể nghe", "Sách: chương 1 đã sẵn sàng", "book-1")
APP = object()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[messaging.Message]:
    """Messages passed to ``messaging.send``; the Firebase app is a sentinel."""
    calls: list[messaging.Message] = []

    def send(message: messaging.Message, dry_run: bool = False, app: Any = None) -> str:
        assert app is APP
        calls.append(message)
        return "projects/p/messages/1"

    monkeypatch.setattr(messaging, "send", send)
    monkeypatch.setattr(FcmSender, "_get_app", lambda self: APP)
    return calls


def _raise(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    def send(message: messaging.Message, dry_run: bool = False, app: Any = None) -> str:
        raise exc

    monkeypatch.setattr(messaging, "send", send)
    monkeypatch.setattr(FcmSender, "_get_app", lambda self: APP)


def test_data_only_message() -> None:
    msg = build_message(TOKEN, DATA, None)
    assert msg.token == TOKEN and msg.data == DATA and msg.notification is None
    assert msg.android is not None and msg.android.priority == "high"
    assert msg.android.notification is None
    assert msg.apns is not None
    assert msg.apns.headers == {"apns-push-type": "background", "apns-priority": "5"}
    assert msg.apns.payload is not None
    aps = msg.apns.payload.aps
    assert aps.content_available is True and aps.alert is None and aps.sound is None


def test_visible_message() -> None:
    msg = build_message(TOKEN, DATA, NOTE)
    assert msg.data == DATA
    assert msg.notification is not None
    assert (msg.notification.title, msg.notification.body) == (NOTE.title, NOTE.body)
    assert msg.android is not None and msg.android.collapse_key == "book-1"
    assert msg.android.notification is not None and msg.android.notification.tag == "book-1"
    assert msg.apns is not None and msg.apns.headers is not None
    assert msg.apns.headers["apns-collapse-id"] == "book-1"
    assert msg.apns.headers["apns-push-type"] == "alert"
    assert msg.apns.payload is not None
    alert = msg.apns.payload.aps.alert
    assert isinstance(alert, messaging.ApsAlert) and alert.title == NOTE.title


async def test_send_ok(sent: list[messaging.Message]) -> None:
    result = await FcmSender(Path("unused.json")).send(TOKEN, data=DATA, notification=NOTE)
    assert result == SendResult(ok=True)
    assert len(sent) == 1 and sent[0].token == TOKEN


@pytest.mark.parametrize(
    "exc",
    [
        messaging.UnregisteredError("Requested entity was not found."),
        messaging.SenderIdMismatchError("SenderId mismatch"),
        exceptions.InvalidArgumentError(
            "The registration token is not a valid FCM registration token"
        ),
    ],
)
async def test_token_errors_mark_invalid_token(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    _raise(monkeypatch, exc)
    result = await FcmSender(Path("unused.json")).send(TOKEN, data=DATA, notification=None)
    assert result.ok is False and result.invalid_token is True
    assert result.error is not None and TOKEN not in result.error


@pytest.mark.parametrize(
    "exc",
    [
        exceptions.UnavailableError("FCM unavailable"),
        exceptions.InternalError("internal"),
        messaging.QuotaExceededError("quota"),
        exceptions.InvalidArgumentError("Invalid JSON payload received"),
    ],
)
async def test_other_errors_are_not_token_errors(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    _raise(monkeypatch, exc)
    result = await FcmSender(Path("unused.json")).send(TOKEN, data=DATA, notification=None)
    assert result.ok is False and result.invalid_token is False
    assert result.error is not None and type(exc).__name__ in result.error


def test_firebase_app_initialized_once(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[tuple[Any, str]] = []

    def get_app(name: str) -> Any:
        raise ValueError(name)

    def initialize_app(cred: Any, options: Any = None, name: str = "[DEFAULT]") -> Any:
        created.append((cred, name))
        return APP

    monkeypatch.setattr(fcm.firebase_admin, "get_app", get_app)
    monkeypatch.setattr(fcm.firebase_admin, "initialize_app", initialize_app)
    monkeypatch.setattr(fcm.credentials, "Certificate", lambda path: f"cert:{path}")

    sender = FcmSender(Path("/secrets/sa.json"))
    assert sender._get_app() is APP
    assert sender._get_app() is APP
    assert created == [("cert:/secrets/sa.json", fcm.FIREBASE_APP_NAME)]


def test_factory_and_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(fcm, "_sender", None)
    monkeypatch.setattr(fcm, "FCM_SECRET_FILE", tmp_path / "missing")
    assert isinstance(fcm.make_push_sender(Settings(fcm_credentials_path=None)), NoopSender)

    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    configured = fcm.make_push_sender(Settings(fcm_credentials_path=sa))
    assert isinstance(configured, FcmSender) and configured.credentials_path == sa

    # Docker secret used when the setting is unset.
    monkeypatch.setattr(fcm, "FCM_SECRET_FILE", sa)
    from_secret = fcm.make_push_sender(Settings(fcm_credentials_path=None))
    assert isinstance(from_secret, FcmSender) and from_secret.credentials_path == sa

    # An empty placeholder secret means "not configured".
    empty = tmp_path / "empty.json"
    empty.write_text("")
    monkeypatch.setattr(fcm, "FCM_SECRET_FILE", empty)
    assert isinstance(fcm.make_push_sender(Settings(fcm_credentials_path=None)), NoopSender)
    assert isinstance(fcm.make_push_sender(Settings(fcm_credentials_path=empty)), NoopSender)

    fake = NoopSender()
    with override_push_sender(fake):
        assert get_push_sender(Settings()) is fake
    assert get_push_sender(Settings()) is not fake


def test_short_token_truncates() -> None:
    assert short_token(TOKEN) == "fcm-toke…"
    assert TOKEN not in short_token(TOKEN)
