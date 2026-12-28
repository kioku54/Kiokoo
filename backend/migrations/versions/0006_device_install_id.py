"""devices.install_id: re-login from the same app installation reuses its device row.

Unique per user among non-revoked devices (a revoked device's installation gets a new row).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("install_id", sa.String(length=64), nullable=True))
    op.create_index(
        "uq_devices_user_id_install_id",
        "devices",
        ["user_id", "install_id"],
        unique=True,
        postgresql_where=sa.text("install_id IS NOT NULL AND revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_devices_user_id_install_id", table_name="devices")
    op.drop_column("devices", "install_id")
