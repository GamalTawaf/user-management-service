"""Concurrent creates on real, separately committed Postgres connections."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from operator import attrgetter

import pytest
from app.db import Base, get_db
from app.identity.auth import mint_token
from app.identity.models import User, UserRole, UserStatus
from app.identity.passwords import hash_password
from app.main import app
from app.users import router, service
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tests.conftest import assert_has_error_code, auth

EMAIL = "raced@example.com"


@pytest.fixture
def race(engine, monkeypatch):
    """Yield (post, sessions). Both creates pass the email pre-check before either inserts."""
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    admin = User(
        uuid=uuid.uuid4(),
        email="race-admin@example.com",
        display_name="Race Admin",
        role=UserRole.admin,
        status=UserStatus.active,
    )
    with sessions() as db:
        db.add(admin)
        db.commit()

    def _get_db():
        with sessions() as db:
            yield db

    barrier = threading.Barrier(2)

    def _hash_together(password: str) -> str:
        barrier.wait(timeout=10)
        return hash_password(password)

    monkeypatch.setattr(service, "hash_password", _hash_together)
    monkeypatch.setitem(app.dependency_overrides, get_db, _get_db)
    headers = auth(mint_token(admin))
    body = {"email": EMAIL, "display_name": "Raced", "password": "password12345"}

    def _post(client: TestClient, key: str | None):
        extra = {} if key is None else {"Idempotency-Key": key}
        return client.post("/v1/users", headers={**headers, **extra}, json=body)

    def _race(keys):
        with (
            TestClient(app, raise_server_exceptions=False) as client,
            ThreadPoolExecutor(2) as pool,
        ):
            futures = [pool.submit(_post, client, key) for key in keys]
            responses = [future.result() for future in futures]
        return sorted(responses, key=attrgetter("status_code"))

    try:
        yield _race, sessions
    finally:
        # TRUNCATE, not DELETE: leave no dead rows to perturb heap order in later tests.
        tables = ", ".join(str(table) for table in Base.metadata.sorted_tables)
        with engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {tables}"))


@pytest.mark.parametrize("keys", [(None, None), ("key-a", "key-b")])
def test_same_email_race_loser_gets_email_taken(race, keys):
    run, sessions = race
    winner, loser = run(keys)
    assert [winner.status_code, loser.status_code] == [201, 422], loser.text
    assert_has_error_code(
        loser, "email_taken", field="email", message="Email is already registered"
    )
    with sessions() as db:
        count = select(func.count()).select_from(User).where(User.email == EMAIL)
        assert db.scalar(count) == 1


def test_same_key_race_replays_winner(race):
    run, _sessions = race
    first, second = run(("same", "same"))
    assert [first.status_code, second.status_code] == [201, 201], second.text
    assert first.json() == second.json()


@pytest.mark.parametrize("key", [None, "some-key"])
def test_unrelated_integrity_error_is_not_reported_as_email_taken(
    client: TestClient, db: Session, monkeypatch, key
):
    def _fail(*_a, **_k):
        raise IntegrityError("INSERT", None, Exception("some other constraint"))

    def _keep_fixture_transaction():
        return None

    monkeypatch.setattr(router, "create_user_svc", _fail)
    monkeypatch.setattr(db, "rollback", _keep_fixture_transaction)
    headers = auth(client.seed["tokens"]["admin"])
    if key is not None:
        headers["Idempotency-Key"] = key
    with pytest.raises(IntegrityError):
        client.post(
            "/v1/users", headers=headers, json={"email": "x@example.com", "display_name": "X"}
        )
