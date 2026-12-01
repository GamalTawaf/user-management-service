"""Add token versions and remember the status a disabled user had.

Revision ID: 20261203_lifecycle
Revises: 20261202_outbox
Create Date: 2026-12-03
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_lifecycle"
down_revision: Union[str, None] = "20261202_outbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "user_mgmt"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), server_default="0", nullable=False),
        schema=SCHEMA,
    )
    status = postgresql.ENUM(name="user_status", schema=SCHEMA, create_type=False)
    op.add_column(
        "users", sa.Column("status_before_disable", status, nullable=True), schema=SCHEMA
    )


def downgrade() -> None:
    op.drop_column("users", "status_before_disable", schema=SCHEMA)
    op.drop_column("users", "token_version", schema=SCHEMA)
