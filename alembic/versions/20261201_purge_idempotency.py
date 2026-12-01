"""Purge idempotency records whose unkeyed request hash covered the password.

Records are only retry state; users are untouched. A retry of a create made
before this migration gets email_taken instead of a replay.

Revision ID: 20261201_purge_idem
Revises: 20261127_password
Create Date: 2026-12-01
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261201_purge_idem"
down_revision: Union[str, None] = "20261127_password"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "user_mgmt"


def upgrade() -> None:
    op.execute(sa.text(f"DELETE FROM {SCHEMA}.user_idempotency_keys"))


def downgrade() -> None:
    pass  # purged records cannot be restored
