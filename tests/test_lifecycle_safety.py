"""Lifecycle rules under concurrency, and token revocation."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from operator import attrgetter

import pytest
from app.db import Base, get_db
from app.identity.auth import mint_token
from app.identity.models import User, UserRole, UserStatus
from app.identity.schemas import UserContext
from app.main import app
from app.shared.errors import ForbiddenError
from app.users import service
from app.users.helpers import lock_for_admin
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from tests.conftest import SEED_PASSWORD, assert_detail, auth, latest_audit, role_headers

NEW_PASSWORD = "a-new-password-9"


@pytest.fixture
def two_admins(engine, monkeypatch):
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    admins = [
        User(
            uuid=uuid.uuid4(),
            email=f"race{i}@example.com",
            display_name="R",
            role=UserRole.admin,
            status=UserStatus.active,
        )
        for i in range(2)
    ]
    with sessions() as db:
        db.add_all(admins)
        db.commit()

    def _get_db():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, _get_db)
    yield admins
    tables = ", ".join(str(table) for table in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables}"))


@pytest.mark.parametrize("attempt", range(5))
@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [("POST", "/disable", None), ("PATCH", "", {"role": "member"})],
)
def test_admins_removing_each_other_leaves_exactly_one(
    two_admins, monkeypatch, attempt, method, suffix, body
):
    # Both requests pass the role check before either takes a lock.
    barrier = threading.Barrier(2)

    def _lock_together(db, admin, user_id):
        barrier.wait(timeout=10)
        return lock_for_admin(db, admin, user_id)

    monkeypatch.setattr(service, "lock_for_admin", _lock_together)
    first, second = two_admins
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        ThreadPoolExecutor(2) as pool,
    ):
        futures = []
        for actor, target in ((first, second), (second, first)):
            headers = auth(mint_token(actor))
            path = f"/v1/users/{target.uuid}{suffix}"
            futures.append(pool.submit(client.request, method, path, headers=headers, json=body))
        responses = [future.result() for future in futures]
    winner, loser = sorted(responses, key=attrgetter("status_code"))
    assert winner.status_code == 200
    assert_detail(loser, 403, "Forbidden")


def test_admin_cannot_change_own_role(client: TestClient):
    path = f"/v1/users/{client.seed['admin'].uuid}"
    headers = role_headers(client, "admin")
    assert_detail(
        client.patch(path, headers=headers, json={"role": "member"}),
        403,
        "Cannot change your own role",
    )
    same = client.patch(path, headers=headers, json={"role": "admin", "display_name": "Me"})
    assert same.status_code == 200


def test_enable_restores_invited_status(client: TestClient):
    path = f"/v1/users/{client.seed['invited'].uuid}"
    headers = role_headers(client, "admin")
    assert client.post(f"{path}/disable", headers=headers).status_code == 200
    enabled = client.post(f"{path}/enable", headers=headers)
    assert enabled.json()["status"] == "invited"
    audit = latest_audit(client, str(client.seed["invited"].uuid), "user_enable")
    assert audit["payload"]["to"] == "invited"
    assert client.post(f"{path}/activate", headers=headers).status_code == 200
    assert client.post(f"{path}/disable", headers=headers).status_code == 200
    assert client.post(f"{path}/enable", headers=headers).json()["status"] == "active"


def test_disable_revokes_tokens_even_after_enable(client: TestClient):
    path = f"/v1/users/{client.seed['member'].uuid}"
    old = role_headers(client, "member")
    for action in ("disable", "enable"):
        client.post(f"{path}/{action}", headers=role_headers(client, "admin"))
    assert_detail(client.get("/v1/me", headers=old), 401, "Token revoked")
    body = {"email": "member@example.com", "password": SEED_PASSWORD}
    token = client.post("/v1/auth/login", json=body).json()["access_token"]
    assert client.get("/v1/me", headers=auth(token)).status_code == 200


def login_status(client: TestClient, email: str, password: str) -> int:
    body = {"email": email, "password": password}
    return client.post("/v1/auth/login", json=body).status_code


def test_change_own_password(client: TestClient):
    old = role_headers(client, "member")
    body = {"current_password": SEED_PASSWORD, "new_password": NEW_PASSWORD}
    assert client.post("/v1/me/password", headers=old, json=body).status_code == 204
    assert client.get("/v1/me", headers=old).status_code == 401
    assert login_status(client, "member@example.com", SEED_PASSWORD) == 401
    assert login_status(client, "member@example.com", NEW_PASSWORD) == 200
    member_id = str(client.seed["member"].uuid)
    row = latest_audit(client, member_id, "password_change")
    assert row["actor_user_id"] == member_id
    assert row["payload"] == {"user_id": member_id}


def test_change_password_requires_current_one(client: TestClient):
    headers = role_headers(client, "member")
    body = {"current_password": "not-my-password", "new_password": NEW_PASSWORD}
    response = client.post("/v1/me/password", headers=headers, json=body)
    assert_detail(response, 403, "Current password is incorrect")
    assert client.get("/v1/me", headers=headers).status_code == 200
    assert login_status(client, "member@example.com", SEED_PASSWORD) == 200


def test_change_password_guessing_is_limited(client: TestClient):
    headers = role_headers(client, "member")
    body = {"current_password": "not-my-password", "new_password": NEW_PASSWORD}
    codes = [
        client.post("/v1/me/password", headers=headers, json=body).status_code for _ in range(11)
    ]
    assert codes == [403] * 10 + [429]


def test_user_without_password_cannot_use_change(client: TestClient):
    client.seed["member"].password_hash = None
    body = {"current_password": SEED_PASSWORD, "new_password": NEW_PASSWORD}
    response = client.post("/v1/me/password", headers=role_headers(client, "member"), json=body)
    assert_detail(response, 403, "Current password is incorrect")


def test_admin_sets_password_for_invited_user_who_can_then_log_in(client: TestClient):
    path = f"/v1/users/{client.seed['invited'].uuid}"
    headers = role_headers(client, "admin")
    body = {"new_password": NEW_PASSWORD}
    assert client.post(f"{path}/password", headers=headers, json=body).status_code == 204
    assert client.post(f"{path}/activate", headers=headers).status_code == 200
    assert login_status(client, "invited@example.com", NEW_PASSWORD) == 200
    row = latest_audit(client, str(client.seed["invited"].uuid), "password_set")
    assert row["actor_user_id"] == str(client.seed["admin"].uuid)
    assert NEW_PASSWORD not in str(row)


def test_admin_set_password_revokes_tokens(client: TestClient):
    path = f"/v1/users/{client.seed['member'].uuid}/password"
    old = role_headers(client, "member")
    body = {"new_password": NEW_PASSWORD}
    client.post(path, headers=role_headers(client, "admin"), json=body)
    assert client.get("/v1/me", headers=old).status_code == 401


@pytest.mark.parametrize("role", ["member", "auditor"])
def test_only_admin_sets_passwords(client: TestClient, role: str):
    path = f"/v1/users/{client.seed['admin'].uuid}/password"
    body = {"new_password": NEW_PASSWORD}
    response = client.post(path, headers=role_headers(client, role), json=body)
    assert response.status_code == 403


def test_admin_cannot_bypass_current_password_on_self(client: TestClient):
    path = f"/v1/users/{client.seed['admin'].uuid}/password"
    body = {"new_password": NEW_PASSWORD}
    response = client.post(path, headers=role_headers(client, "admin"), json=body)
    assert_detail(response, 403, "Use /v1/me/password to change your own password")


def test_new_password_is_validated(client: TestClient):
    path = f"/v1/users/{client.seed['member'].uuid}/password"
    for bad in ("short", "x" * 73, "password\x0012345"):
        response = client.post(
            path, headers=role_headers(client, "admin"), json={"new_password": bad}
        )
        assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("PATCH", "", {"display_name": "X"}),
        ("POST", "/disable", None),
        ("POST", "/enable", None),
        ("POST", "/activate", None),
        ("POST", "/password", {"new_password": NEW_PASSWORD}),
    ],
)
def test_admin_action_on_unknown_user_is_404(client: TestClient, method, suffix, body):
    path = f"/v1/users/{uuid.uuid4()}{suffix}"
    response = client.request(method, path, headers=role_headers(client, "admin"), json=body)
    assert_detail(response, 404, "User not found")


def test_password_mutations_log_action(client: TestClient, caplog):
    member_id = str(client.seed["member"].uuid)
    body = {"new_password": NEW_PASSWORD}
    with caplog.at_level("INFO", logger="app.users.service"):
        client.post(
            f"/v1/users/{member_id}/password", headers=role_headers(client, "admin"), json=body
        )
    messages = [record.getMessage() for record in caplog.records]
    assert f"user_mutation action=password_set user_id={member_id}" in messages


def test_every_revocation_advances_the_version_by_one(client: TestClient, db):
    # From a nonzero start: a reset or decrement would revive an older token.
    member = client.seed["member"]
    member.token_version = 5
    db.flush()
    headers = role_headers(client, "admin")
    path = f"/v1/users/{member.uuid}"
    seen = []
    body = {"new_password": NEW_PASSWORD}
    for suffix, json in (("password", body), ("disable", None)):
        client.post(f"{path}/{suffix}", headers=headers, json=json)
        db.refresh(member)
        seen.append(member.token_version)
    assert seen == [6, 7]
    row = latest_audit(client, str(member.uuid), "password_set")
    assert row["payload"] == {"user_id": str(member.uuid)}


def captured_sql(db, call) -> list[str]:
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", _capture)
    try:
        call()
    finally:
        event.remove(bind, "before_cursor_execute", _capture)
    return statements


def test_admin_lock_takes_rows_in_id_order(client: TestClient, db):
    path = f"/v1/users/{client.seed['member'].uuid}/disable"

    def _disable():
        client.post(path, headers=role_headers(client, "admin"))

    locks = [sql for sql in captured_sql(db, _disable) if "FOR UPDATE" in sql]
    assert len(locks) == 1
    assert "ORDER BY" in locks[0]


def test_reads_do_not_lock(client: TestClient, db):
    path = f"/v1/users/{client.seed['member'].uuid}"

    def _read():
        client.get(path, headers=role_headers(client, "admin"))

    assert not [sql for sql in captured_sql(db, _read) if "FOR UPDATE" in sql]


def test_reading_an_unknown_user_is_404(client: TestClient):
    response = client.get(f"/v1/users/{uuid.uuid4()}", headers=role_headers(client, "admin"))
    assert_detail(response, 404, "User not found")


def test_password_change_locks_the_row(client: TestClient, db):
    body = {"current_password": SEED_PASSWORD, "new_password": NEW_PASSWORD}

    def _change():
        client.post("/v1/me/password", headers=role_headers(client, "member"), json=body)

    assert any("FOR UPDATE" in sql for sql in captured_sql(db, _change))


def test_admin_recheck_ignores_a_stale_cached_actor(two_admins, engine):
    actor, target = two_admins
    ctx = UserContext(user_id=actor.uuid, role=actor.role, status=actor.status)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with sessions() as db, sessions() as other:
        cached = db.get(User, actor.uuid)  # this reference keeps the row in the identity map
        other.get(User, actor.uuid).role = UserRole.member
        other.commit()
        assert cached.role == UserRole.admin
        with pytest.raises(ForbiddenError):
            lock_for_admin(db, ctx, target.uuid)
