"""Match the models, index the user list, and make audit_events append-only.

Revision ID: 20261204_match_models
Revises: 20261203_lifecycle
Create Date: 2026-12-04
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_match_models"
down_revision: Union[str, None] = "20261203_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "user_mgmt"
TIMESTAMPS = (
    ("audit_events", "at"),
    ("organizations", "created_at"),
    ("outbox_events", "created_at"),
    ("user_idempotency_keys", "created_at"),
    ("users", "created_at"),
)


def upgrade() -> None:
    for table, column in TIMESTAMPS:
        op.execute(
            sa.text(f"UPDATE {SCHEMA}.{table} SET {column} = now() WHERE {column} IS NULL")
        )
        op.alter_column(table, column, nullable=False, schema=SCHEMA)
    op.create_index("ix_users_created_id", "users", ["created_at", "id"], schema=SCHEMA)
    op.execute(
        sa.text(
            f"""
            CREATE FUNCTION {SCHEMA}.reject_audit_change() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'audit_events is append-only';
            END $$
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            CREATE TRIGGER audit_events_append_only
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {SCHEMA}.audit_events
            FOR EACH STATEMENT EXECUTE FUNCTION {SCHEMA}.reject_audit_change()
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text(f"DROP TRIGGER audit_events_append_only ON {SCHEMA}.audit_events"))
    op.execute(sa.text(f"DROP FUNCTION {SCHEMA}.reject_audit_change()"))
    op.drop_index("ix_users_created_id", table_name="users", schema=SCHEMA)
    for table, column in TIMESTAMPS:
        op.alter_column(table, column, nullable=True, schema=SCHEMA)
