"""chapter_audio.synth_started_at / eta_predicted_at: ETA accuracy samples (G5, M1.10).

The dispatcher stamps both when a chapter's synthesis is first claimed; the assembler turns
them into an ``eta_samples`` row when the chapter is done, then clears them.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chapter_audio", sa.Column("synth_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "chapter_audio", sa.Column("eta_predicted_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("chapter_audio", "eta_predicted_at")
    op.drop_column("chapter_audio", "synth_started_at")
