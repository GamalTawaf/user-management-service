"""Run the shipped migrations in a scratch database."""

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.scratch_db import alembic, scratch_database


@pytest.fixture
def scratch_url():
    with scratch_database() as url:
        yield url


def test_upgrade_purges_unkeyed_idempotency_hashes(scratch_url):
    alembic(scratch_url, "upgrade", "20261127_password")
    engine = create_engine(scratch_url, connect_args={"options": "-csearch_path=user_mgmt"})
    user_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, email, display_name, role, status)"
                " VALUES (:id, 'a@b.co', 'A', 'member', 'active')"
            ),
            {"id": user_id},
        )
        conn.execute(
            text(
                "INSERT INTO user_idempotency_keys"
                " (org_scope, key, request_hash, response_status, response_body, user_id)"
                " VALUES ('s', 'k', 'sha256', 201, '{}', :id)"
            ),
            {"id": user_id},
        )
    alembic(scratch_url, "upgrade", "head")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM user_idempotency_keys")) == 0
        assert conn.scalar(text("SELECT count(*) FROM users")) == 1
    engine.dispose()
    alembic(scratch_url, "downgrade", "20261127_password")


def test_models_match_migrations(scratch_url):
    alembic(scratch_url, "upgrade", "head")
    alembic(scratch_url, "check")
    alembic(scratch_url, "downgrade", "base")


@pytest.mark.parametrize(
    "change", ["DELETE FROM audit_events", "UPDATE audit_events SET action='x'"]
)
def test_audit_events_are_append_only(scratch_url, change):
    alembic(scratch_url, "upgrade", "head")
    engine = create_engine(scratch_url, connect_args={"options": "-csearch_path=user_mgmt"})
    user_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, email, display_name, role, status)"
                " VALUES (:id, 'a@b.co', 'A', 'admin', 'active')"
            ),
            {"id": user_id},
        )
        conn.execute(
            text(
                "INSERT INTO audit_events (id, actor_user_id, action, payload)"
                " VALUES (:id, :id, 'created', '{}')"
            ),
            {"id": user_id},
        )
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text(change))
    engine.dispose()
