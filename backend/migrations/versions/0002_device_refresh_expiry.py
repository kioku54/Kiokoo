"""devices.refresh_expires_at: 30-day lifetime of the current refresh token (G3).

Existing rows (none expected before the first login exists) get ``now()``, i.e. their refresh
token is already expired and the device must log in again.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column(
            "refresh_expires_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    # The default only backfills existing rows; the app always sets the value explicitly.
    op.alter_column("devices", "refresh_expires_at", server_default=None)


def downgrade() -> None:
    op.drop_column("devices", "refresh_expires_at")
