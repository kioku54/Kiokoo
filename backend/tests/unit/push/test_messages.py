"""Data payload and visible notification of a chapter push (modes, hide_titles, milestones)."""

import uuid

import pytest

from app.core.settings_store import NotificationMode, NotificationPrefs
from app.push.fcm import Notification
from app.push.messages import ChapterPush, Milestone, push_data, visible_notification

BOOK_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
RENDER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
CHAPTER_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
COLLAPSE = f"book-{BOOK_ID}"


def _push(
    milestone: Milestone | None, *, idx: int = 0, chapter_title: str | None = "Chương ba"
) -> ChapterPush:
    return ChapterPush(
        book_id=BOOK_ID,
        render_id=RENDER_ID,
        chapter_id=CHAPTER_ID,
        chapter_idx=idx,
        milestone=milestone,
        book_title="Dế Mèn",
        chapter_title=chapter_title,
    )


def _prefs(mode: NotificationMode = "milestones", hide_titles: bool = False) -> NotificationPrefs:
    return NotificationPrefs(mode=mode, hide_titles=hide_titles)


@pytest.mark.parametrize(
    ("milestone", "type_"),
    [(None, "chapter_ready"), ("first_chapter", "chapter_ready"), ("book_done", "book_done")],
)
def test_push_data(milestone: Milestone | None, type_: str) -> None:
    assert push_data(_push(milestone, idx=2)) == {
        "type": type_,
        "book_id": str(BOOK_ID),
        "render_id": str(RENDER_ID),
        "chapter_id": str(CHAPTER_ID),
        "chapter_idx": "2",
    }


def test_milestones_mode() -> None:
    prefs = _prefs()
    assert visible_notification(_push(None, idx=2), prefs) is None
    assert visible_notification(_push("first_chapter"), prefs) == Notification(
        "Đã có thể nghe", "Dế Mèn: chương 1 đã sẵn sàng", COLLAPSE
    )
    assert visible_notification(_push("book_done", idx=5), prefs) == Notification(
        "Sách đã sẵn sàng", "Dế Mèn: đã xử lý xong toàn bộ", COLLAPSE
    )


def test_every_chapter_mode() -> None:
    prefs = _prefs("every_chapter")
    assert visible_notification(_push(None, idx=2), prefs) == Notification(
        "Chương mới", "Dế Mèn: Chương ba", COLLAPSE
    )
    # Untitled chapter: its number.
    plain = visible_notification(_push(None, idx=2, chapter_title=""), prefs)
    assert plain is not None and plain.body == "Dế Mèn: chương 3"
    # Milestones keep their own text.
    done = visible_notification(_push("book_done"), prefs)
    assert done is not None and done.title == "Sách đã sẵn sàng"


@pytest.mark.parametrize("milestone", [None, "first_chapter", "book_done"])
def test_off_mode(milestone: Milestone | None) -> None:
    assert visible_notification(_push(milestone), _prefs("off")) is None


def test_hide_titles() -> None:
    first = visible_notification(_push("first_chapter"), _prefs(hide_titles=True))
    assert first is not None and first.body == "Sách của bạn: chương 1 đã sẵn sàng"
    done = visible_notification(_push("book_done"), _prefs(hide_titles=True))
    assert done is not None and done.body == "Sách của bạn: đã xử lý xong toàn bộ"
    chapter = visible_notification(_push(None, idx=2), _prefs("every_chapter", hide_titles=True))
    assert chapter is not None and chapter.body == "Sách của bạn: chương 3"
    for n in (first, done, chapter):
        assert "Dế Mèn" not in n.title + n.body and "Chương ba" not in n.body
