"""Push senders: ``FcmSender`` (firebase-admin) and ``NoopSender`` (FCM not configured).

A message always carries ``data`` (string values only, read by the app to re-sync). With a
``Notification`` it is also shown to the user:

- data only: Android priority ``high``; APNs ``content-available: 1`` with
  ``apns-push-type: background`` and ``apns-priority: 5`` (Apple rejects priority 10 for
  background pushes and may still delay or drop them, so the app re-syncs on open).
- visible: title/body, plus ``collapse`` as Android ``collapse_key`` and notification ``tag``
  and as ``apns-collapse-id``: a newer notification of the same book replaces the previous one
  (this also hides duplicates when a job is retried).

``FcmSender.send`` maps token errors (``UnregisteredError``, ``SenderIdMismatchError``,
``InvalidArgumentError`` about the registration token) to ``invalid_token=True``; other
Firebase errors are returned as not ok (the caller retries the job).

Handlers get the sender from :func:`get_push_sender`; tests swap it with
:func:`override_push_sender`.
"""

import asyncio
import contextlib
import threading
import warnings
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import firebase_admin
from firebase_admin import credentials, exceptions, messaging

from app.core.config import SECRETS_DIR, Settings
from app.core.logging import get_logger

log = get_logger(__name__)

FCM_SECRET_FILE = Path(SECRETS_DIR) / "fcm_service_account"
FIREBASE_APP_NAME = "kioku"


@dataclass(frozen=True)
class Notification:
    title: str
    body: str
    collapse: str  # replaces an earlier notification with the same key (one per book)


@dataclass(frozen=True)
class SendResult:
    ok: bool
    invalid_token: bool = False
    error: str | None = None


class PushSender(Protocol):
    async def send(
        self, token: str, *, data: Mapping[str, str], notification: Notification | None
    ) -> SendResult: ...


def short_token(token: str) -> str:
    """Loggable form of a push token (never log it in full)."""
    return f"{token[:8]}…" if len(token) > 8 else "…"


# ---- Message building -------------------------------------------------------------------------


def build_message(
    token: str, data: Mapping[str, str], notification: Notification | None
) -> messaging.Message:
    # firebase-admin 7.8 deprecates ``token`` in favour of ``fid`` (Firebase installation ID),
    # but the app registers an FCM registration token, which ``token`` still targets.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Message.token is deprecated", DeprecationWarning)
        return _build_message(token, data, notification)


def _build_message(
    token: str, data: Mapping[str, str], notification: Notification | None
) -> messaging.Message:
    if notification is None:
        return messaging.Message(
            token=token,
            data=dict(data),
            android=messaging.AndroidConfig(priority="high"),
            apns=messaging.APNSConfig(
                headers={"apns-push-type": "background", "apns-priority": "5"},
                payload=messaging.APNSPayload(aps=messaging.Aps(content_available=True)),
            ),
        )
    return messaging.Message(
        token=token,
        data=dict(data),
        notification=messaging.Notification(title=notification.title, body=notification.body),
        android=messaging.AndroidConfig(
            priority="high",
            collapse_key=notification.collapse,
            notification=messaging.AndroidNotification(tag=notification.collapse),
        ),
        apns=messaging.APNSConfig(
            headers={
                "apns-push-type": "alert",
                "apns-priority": "10",
                "apns-collapse-id": notification.collapse,
            },
            payload=messaging.APNSPayload(
                aps=messaging.Aps(
                    alert=messaging.ApsAlert(title=notification.title, body=notification.body),
                    sound="default",
                    content_available=True,
                    thread_id=notification.collapse,
                )
            ),
        ),
    )


def is_invalid_token_error(exc: exceptions.FirebaseError) -> bool:
    if isinstance(exc, messaging.UnregisteredError | messaging.SenderIdMismatchError):
        return True
    return (
        isinstance(exc, exceptions.InvalidArgumentError)
        and "registration token" in str(exc).lower()
    )


# ---- Senders ----------------------------------------------------------------------------------


class FcmSender:
    """Sends through firebase-admin; the Firebase app is initialized lazily, once."""

    def __init__(self, credentials_path: Path) -> None:
        self.credentials_path = credentials_path
        self._app: firebase_admin.App | None = None
        self._lock = threading.Lock()

    def _get_app(self) -> firebase_admin.App:
        with self._lock:
            app = self._app
            if app is None:
                try:
                    app = firebase_admin.get_app(FIREBASE_APP_NAME)
                except ValueError:
                    cred = credentials.Certificate(str(self.credentials_path))
                    app = firebase_admin.initialize_app(cred, name=FIREBASE_APP_NAME)
                self._app = app
            return app

    def _send_sync(self, message: messaging.Message) -> str:
        return messaging.send(message, app=self._get_app())

    async def send(
        self, token: str, *, data: Mapping[str, str], notification: Notification | None
    ) -> SendResult:
        message = build_message(token, data, notification)
        try:
            await asyncio.to_thread(self._send_sync, message)
        except exceptions.FirebaseError as exc:
            invalid = is_invalid_token_error(exc)
            error = f"{type(exc).__name__}: {exc.code}"
            log.warning(
                "push.send_failed", token=short_token(token), error=error, invalid_token=invalid
            )
            return SendResult(ok=False, invalid_token=invalid, error=error)
        return SendResult(ok=True)


class NoopSender:
    """FCM not configured (dev, tests): log what would be sent."""

    async def send(
        self, token: str, *, data: Mapping[str, str], notification: Notification | None
    ) -> SendResult:
        log.info(
            "push.noop",
            token=short_token(token),
            data=dict(data),
            visible=notification is not None,
        )
        return SendResult(ok=True)


# ---- Process-wide sender ----------------------------------------------------------------------

_sender: PushSender | None = None
_override: PushSender | None = None


def fcm_credentials(settings: Settings) -> Path | None:
    """Service-account file: the explicit setting, else the Docker secret, else None."""
    for path in (settings.fcm_credentials_path, FCM_SECRET_FILE):
        # An empty file is a placeholder secret (gen-secrets.sh --placeholders): not configured.
        if path is not None and path.is_file() and path.stat().st_size > 0:
            return path
    return None


def make_push_sender(settings: Settings) -> PushSender:
    path = fcm_credentials(settings)
    if path is None:
        log.warning("push.fcm_not_configured")
        return NoopSender()
    return FcmSender(path)


def get_push_sender(settings: Settings) -> PushSender:
    """The process-wide sender (or the test override)."""
    global _sender
    if _override is not None:
        return _override
    if _sender is None:
        _sender = make_push_sender(settings)
    return _sender


@contextlib.contextmanager
def override_push_sender(sender: PushSender) -> Iterator[PushSender]:
    """Make ``send_push`` use ``sender`` inside the ``with`` block (tests)."""
    global _override
    previous, _override = _override, sender
    try:
        yield sender
    finally:
        _override = previous
