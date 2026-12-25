"""State machines for ``books.status``, ``chapter_audio.status`` and ``jobs.status``.

The edge tables follow ``docs/diagrams/05-state-machines.d2``. Deviations from the diagram
(agreed in the implementation plan, M1.2):

* books: ``uploading -> removed`` (upload abandoned for 24 h) is a DELETE of the row, not a
  status, so it is not an edge here.
* books: ``failed -> uploaded`` added (M1.9b). ``POST /processing/{id}/retry`` on a failed book
  whose source object still exists re-runs ``parse_book`` (a failed upload deletes the object,
  so it can only be retried by uploading again).
* chapter_audio: ``synthesizing -> pending`` added. The dispatcher returns a chapter to
  ``pending`` when it yields to higher-priority work, when the render is paused or cancelled,
  and when the reaper recovers a job whose heartbeat was lost.
* chapter_audio: ``stale -> pending`` added, so a stale chapter can be re-queued (and handled
  like any other pending chapter) instead of only being claimed directly.
* chapter_audio: ``assembling -> pending`` added (M1.8b). ``assemble_chapter`` finds a segment
  WAV missing that is not a recorded failure (cache expired or text changed): the chapter goes
  back to ``pending`` and a new ``synth_chapter`` job renders the missing segments.
* jobs: ``running -> cancelled`` added. Cancelling a render stops its running job after the
  current batch (architecture §7, lifecycle step 5).

Every status change of these three tables must go through :func:`transition`, which applies
the change atomically with a guarded ``UPDATE ... WHERE status = ANY(:allowed_from)`` so two
concurrent writers can never both win.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import ColumnElement, and_, any_, bindparam, inspect, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text

from app.models import Book, ChapterAudio, Job
from app.models.base import Base
from app.models.enums import BookStatus, ChapterAudioStatus, JobStatus


@dataclass(frozen=True)
class StateMachine:
    name: str
    states: type[StrEnum]
    edges: frozenset[tuple[StrEnum, StrEnum]]

    def can_transition(self, from_: StrEnum, to: StrEnum) -> bool:
        # StrEnum members compare equal to their string value, so check the type explicitly:
        # BookStatus.FAILED must not be accepted where a JobStatus is expected.
        if not (isinstance(from_, self.states) and isinstance(to, self.states)):
            return False
        return (from_, to) in self.edges

    def allowed_from(self, to: StrEnum) -> tuple[StrEnum, ...]:
        """States that may move to ``to``, in enum declaration order."""
        return tuple(s for s in self.states if (s, to) in self.edges)


def _machine[S: StrEnum](name: str, states: type[S], edges: Iterable[tuple[S, S]]) -> StateMachine:
    edge_set = frozenset(edges)
    for a, b in edge_set:
        if not (isinstance(a, states) and isinstance(b, states)):
            raise TypeError(f"{name}: edge {a!r} -> {b!r} is not of {states.__name__}")
    return StateMachine(
        name=name, states=states, edges=cast(frozenset[tuple[StrEnum, StrEnum]], edge_set)
    )


_B = BookStatus
BOOK = _machine(
    "books.status",
    BookStatus,
    [
        (_B.UPLOADING, _B.UPLOADED),  # valid POST /uploaded
        (_B.UPLOADING, _B.FAILED),  # wrong size or sha256
        (_B.UPLOADED, _B.REVIEW),  # parse_book done
        (_B.UPLOADED, _B.FAILED),  # parse failed 3 times
        (_B.REVIEW, _B.READY),  # POST /confirm
        (_B.FAILED, _B.UPLOADED),  # deviation: Processing "retry" re-parses the stored source
    ],
)

_C = ChapterAudioStatus
CHAPTER_AUDIO = _machine(
    "chapter_audio.status",
    ChapterAudioStatus,
    [
        (_C.PENDING, _C.SYNTHESIZING),  # dispatcher claim
        (_C.SYNTHESIZING, _C.ASSEMBLING),  # synth done
        (_C.ASSEMBLING, _C.DONE),  # m4a uploaded -> chapter_ready
        (_C.DONE, _C.STALE),  # text, lexicon or language edited
        (_C.STALE, _C.SYNTHESIZING),  # re-run (priority 500+)
        (_C.SYNTHESIZING, _C.FAILED),  # failed 3 times
        (_C.ASSEMBLING, _C.FAILED),  # failed 3 times
        (_C.FAILED, _C.PENDING),  # retry
        (_C.SYNTHESIZING, _C.PENDING),  # deviation: yield, pause, cancel, reaper
        (_C.STALE, _C.PENDING),  # deviation: re-queue a stale chapter
        (_C.ASSEMBLING, _C.PENDING),  # deviation: segment WAV missing -> synth again
    ],
)

_J = JobStatus
JOB = _machine(
    "jobs.status",
    JobStatus,
    [
        (_J.QUEUED, _J.RUNNING),  # claim (SKIP LOCKED)
        (_J.RUNNING, _J.DONE),
        (_J.RUNNING, _J.QUEUED),  # backoff, heartbeat lost, or yield to higher priority
        (_J.RUNNING, _J.FAILED),  # attempts = 3
        (_J.QUEUED, _J.CANCELLED),  # cancel
        (_J.FAILED, _J.QUEUED),  # retry
        (_J.RUNNING, _J.CANCELLED),  # deviation: cancel stops after the current batch
    ],
)

MACHINES: tuple[StateMachine, ...] = (BOOK, CHAPTER_AUDIO, JOB)

MACHINE_BY_MODEL: Mapping[type[Base], StateMachine] = {
    Book: BOOK,
    ChapterAudio: CHAPTER_AUDIO,
    Job: JOB,
}


def can_transition(machine: StateMachine, from_: StrEnum, to: StrEnum) -> bool:
    """Pure check: is ``from_ -> to`` an edge of ``machine``?"""
    return machine.can_transition(from_, to)


class IllegalTransition(Exception):
    """The row is not in a state that may move to ``to`` (or does not exist)."""

    def __init__(
        self,
        model: type[Base],
        pk: Any,
        to: StrEnum,
        current: StrEnum | None = None,
    ) -> None:
        self.model = model
        self.pk = pk
        self.to = to
        self.current = current
        super().__init__(self._message())

    def _message(self) -> str:
        return (
            f"{self.model.__tablename__} {self.pk!r}: illegal transition "
            f"{self.current} -> {self.to}"
        )


class TransitionTargetNotFound(IllegalTransition):
    """No row matches the primary key. Subclass, so ``except IllegalTransition`` catches it."""

    def _message(self) -> str:
        return f"{self.model.__tablename__} {self.pk!r}: not found (transition to {self.to})"


def _pk_clause(model: type[Base], pk: Any) -> ColumnElement[bool]:
    pk_cols = list(inspect(model).primary_key)
    if isinstance(pk, Mapping):
        values = cast(Mapping[str, Any], pk)
        names = {c.name for c in pk_cols}
        if set(values) != names:
            raise ValueError(f"{model.__name__}: pk must have keys {sorted(names)}, got {pk!r}")
        return and_(*(c == values[c.name] for c in pk_cols))
    if len(pk_cols) != 1:
        raise ValueError(f"{model.__name__} has a composite primary key; pass a dict")
    return pk_cols[0] == pk


async def transition[M: Base](
    session: AsyncSession,
    model: type[M],
    pk: Any,
    to: StrEnum,
    *,
    extra_values: Mapping[str, Any] | None = None,
) -> M:
    """Atomically move one row of ``model`` to status ``to`` and return the updated row.

    Runs a single ``UPDATE ... SET status = :to, <extra_values> WHERE <pk> AND
    status = ANY(:allowed_from) RETURNING *`` in the caller's transaction (no commit).

    ``pk`` is the primary-key value, or a ``{column: value}`` dict (required for composite
    keys such as ``chapter_audio``). ``extra_values`` are other columns to set in the same
    statement (values or SQL expressions such as ``func.now()``).

    Raises :class:`TransitionTargetNotFound` if no row has that key, and
    :class:`IllegalTransition` (with ``current`` set) if the row's status may not move to
    ``to``.
    """
    machine = MACHINE_BY_MODEL.get(model)
    if machine is None:
        raise TypeError(f"{model.__name__} has no state machine")
    if not isinstance(to, machine.states):
        raise TypeError(f"{machine.name}: target must be a {machine.states.__name__}, got {to!r}")
    extra = dict(extra_values or {})
    if "status" in extra:
        raise ValueError("pass the target status as `to`, not in extra_values")

    status_col = model.__table__.c.status
    where = _pk_clause(model, pk)
    allowed = [s.value for s in machine.allowed_from(to)]
    if allowed:
        allowed_param = bindparam("allowed_from", allowed, type_=ARRAY(Text()))
        stmt = (
            update(model)
            .where(where, status_col == any_(allowed_param))
            .values(status=to, **extra)
            .returning(model)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        row = (await session.execute(stmt)).scalars().one_or_none()
        if row is not None:
            return row

    current = (await session.execute(select(status_col).where(where))).scalar_one_or_none()
    if current is None:
        raise TransitionTargetNotFound(model, pk, to)
    raise IllegalTransition(model, pk, to, current)
