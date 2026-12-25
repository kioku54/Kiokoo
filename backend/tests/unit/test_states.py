"""State machine edge tables: every listed edge is allowed, every other pair is rejected.

The expected edges are written out here independently of ``app.core.states`` (diagram 05 plus
the documented deviations), so an accidental edit to either side fails the test.
"""

from enum import StrEnum
from itertools import product

import pytest

from app.core.states import BOOK, CHAPTER_AUDIO, JOB, MACHINES, StateMachine, can_transition
from app.models.enums import BookStatus, ChapterAudioStatus, JobStatus

B, C, J = BookStatus, ChapterAudioStatus, JobStatus

EXPECTED: dict[str, set[tuple[StrEnum, StrEnum]]] = {
    BOOK.name: {
        (B.UPLOADING, B.UPLOADED),
        (B.UPLOADING, B.FAILED),
        (B.UPLOADED, B.REVIEW),
        (B.UPLOADED, B.FAILED),
        (B.REVIEW, B.READY),
        (B.FAILED, B.UPLOADED),  # M1.9b: retry a failed book whose source still exists
    },
    CHAPTER_AUDIO.name: {
        (C.PENDING, C.SYNTHESIZING),
        (C.SYNTHESIZING, C.ASSEMBLING),
        (C.ASSEMBLING, C.DONE),
        (C.DONE, C.STALE),
        (C.STALE, C.SYNTHESIZING),
        (C.SYNTHESIZING, C.FAILED),
        (C.ASSEMBLING, C.FAILED),
        (C.FAILED, C.PENDING),
        (C.SYNTHESIZING, C.PENDING),
        (C.STALE, C.PENDING),
        (C.ASSEMBLING, C.PENDING),
    },
    JOB.name: {
        (J.QUEUED, J.RUNNING),
        (J.RUNNING, J.DONE),
        (J.RUNNING, J.QUEUED),
        (J.RUNNING, J.FAILED),
        (J.QUEUED, J.CANCELLED),
        (J.FAILED, J.QUEUED),
        (J.RUNNING, J.CANCELLED),
    },
}


def _all_pairs() -> list[tuple[StateMachine, StrEnum, StrEnum]]:
    return [(m, a, b) for m in MACHINES for a, b in product(m.states, m.states)]


@pytest.mark.parametrize(
    ("machine", "from_", "to"),
    _all_pairs(),
    ids=lambda v: v.name if isinstance(v, StateMachine) else str(v),
)
def test_cross_product(machine: StateMachine, from_: StrEnum, to: StrEnum) -> None:
    assert can_transition(machine, from_, to) is ((from_, to) in EXPECTED[machine.name])


def test_machines_cover_expected_edges_exactly() -> None:
    assert {m.name: set(m.edges) for m in MACHINES} == EXPECTED


def test_status_of_another_machine_is_rejected() -> None:
    # StrEnum members equal their string value; "failed" exists in all three enums.
    assert can_transition(BOOK, B.UPLOADED, B.FAILED)
    assert not can_transition(BOOK, B.UPLOADED, J.FAILED)
    assert not can_transition(JOB, J.RUNNING, C.FAILED)


def test_allowed_from() -> None:
    assert BOOK.allowed_from(B.FAILED) == (B.UPLOADING, B.UPLOADED)
    assert CHAPTER_AUDIO.allowed_from(C.PENDING) == (
        C.SYNTHESIZING,
        C.ASSEMBLING,
        C.STALE,
        C.FAILED,
    )
    assert JOB.allowed_from(J.QUEUED) == (J.RUNNING, J.FAILED)
    assert BOOK.allowed_from(B.UPLOADING) == ()
    assert BOOK.allowed_from(B.UPLOADED) == (B.UPLOADING, B.FAILED)
