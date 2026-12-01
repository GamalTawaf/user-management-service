"""Schedule outbox retries.

Revision ID: 20261202_outbox
Revises: 20261201_purge_idem
Create Date: 2026-12-02
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261202_outbox"
down_revision: Union[str, None] = "20261201_purge_idem"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "user_mgmt"


def upgrade() -> None:
    op.add_column(
        "outbox_events",
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("outbox_events", "next_attempt_at", schema=SCHEMA)
