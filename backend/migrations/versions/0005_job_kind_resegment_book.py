"""jobs.kind: add ``resegment_book`` (lexicon edits resegment books in the background).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "kind IN ('parse_book', 'synth_chapter', 'assemble_chapter', 'voice_preview', "
    "'send_push', 'delete_objects')"
)
_NEW = (
    "kind IN ('parse_book', 'synth_chapter', 'assemble_chapter', 'voice_preview', "
    "'send_push', 'delete_objects', 'resegment_book')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_jobs_kind"), "jobs", type_="check")
    op.create_check_constraint(op.f("ck_jobs_kind"), "jobs", _NEW)


def downgrade() -> None:
    # Pending resegments are lost; the segments then reflect the lexicon as of the last run.
    op.execute("DELETE FROM jobs WHERE kind = 'resegment_book'")
    op.drop_constraint(op.f("ck_jobs_kind"), "jobs", type_="check")
    op.create_check_constraint(op.f("ck_jobs_kind"), "jobs", _OLD)
