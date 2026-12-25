"""What a ``send_push`` job sends: the data payload and, per preferences, a visible notification.

Data push contract (every value is a string, FCM requirement)::

    {"type": "chapter_ready" | "book_done", "book_id", "render_id", "chapter_id", "chapter_idx"}

``book_done`` is sent for the book's last finished chapter (that chapter is ready too). The
data never carries titles; tapping a visible notification opens ``chapter_id``.
"""

import uuid
from dataclasses import dataclass
from typing import Literal

from app.core.settings_store import NotificationPrefs
from app.push.fcm import Notification

type Milestone = Literal["first_chapter", "book_done"]

GENERIC_BOOK = "Sách của bạn"


@dataclass(frozen=True)
class ChapterPush:
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    chapter_idx: int
    milestone: Milestone | None
    book_title: str
    chapter_title: str | None


def push_data(p: ChapterPush) -> dict[str, str]:
    return {
        "type": "book_done" if p.milestone == "book_done" else "chapter_ready",
        "book_id": str(p.book_id),
        "render_id": str(p.render_id),
        "chapter_id": str(p.chapter_id),
        "chapter_idx": str(p.chapter_idx),
    }


def collapse_key(book_id: uuid.UUID) -> str:
    return f"book-{book_id}"


def visible_notification(p: ChapterPush, prefs: NotificationPrefs) -> Notification | None:
    """The notification to show for this chapter, or None (data push only)."""
    if prefs.mode == "off" or (prefs.mode == "milestones" and p.milestone is None):
        return None
    book = GENERIC_BOOK if prefs.hide_titles else p.book_title
    if p.milestone == "book_done":
        title, body = "Sách đã sẵn sàng", f"{book}: đã xử lý xong toàn bộ"
    elif p.milestone == "first_chapter":
        title, body = "Đã có thể nghe", f"{book}: chương 1 đã sẵn sàng"
    else:
        numbered = f"chương {p.chapter_idx + 1}"
        chapter = numbered if prefs.hide_titles or not p.chapter_title else p.chapter_title
        title, body = "Chương mới", f"{book}: {chapter}"
    return Notification(title=title, body=body, collapse=collapse_key(p.book_id))
