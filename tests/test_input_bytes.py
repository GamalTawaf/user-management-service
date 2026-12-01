"""Text that Postgres or bcrypt cannot store is a 422, never a 500."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import role_headers

TOO_LONG = ["x" * 73, "é" * 37]
BAD_TEXT = "ab\x00cd@example.com"


@pytest.mark.parametrize("password", [*TOO_LONG, "password\x0012345"])
def test_login_rejects_unhashable_password(client: TestClient, password: str):
    body = {"email": "member@example.com", "password": password}
    assert client.post("/v1/auth/login", json=body).status_code == 422


def test_login_rejects_nul_email(client: TestClient):
    body = {"email": BAD_TEXT, "password": "password12345"}
    assert client.post("/v1/auth/login", json=body).status_code == 422


@pytest.mark.parametrize("password", ["x" * 72, "é" * 36])
def test_72_byte_password_round_trips(client: TestClient, password: str):
    body = {
        "email": "max@example.com",
        "display_name": "Max",
        "status": "active",
        "password": password,
    }
    created = client.post("/v1/users", headers=role_headers(client, "admin"), json=body)
    assert created.status_code == 201
    login = {"email": body["email"], "password": password}
    assert client.post("/v1/auth/login", json=login).status_code == 200


@pytest.mark.parametrize(
    "override",
    [
        *({"password": p} for p in TOO_LONG),
        {"password": "password\x0012345"},
        {"email": BAD_TEXT},
        {"display_name": "a\x00b"},
    ],
)
def test_create_user_rejects_unstorable_text(client: TestClient, override: dict):
    body = {"email": "ok@example.com", "display_name": "Ok", **override}
    response = client.post("/v1/users", headers=role_headers(client, "admin"), json=body)
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "path", "role", "body"),
    [
        ("PATCH", "/v1/me", "member", {"display_name": "a\x00b"}),
        ("PATCH", "/v1/users/{member}", "admin", {"display_name": "a\x00b"}),
        ("POST", "/v1/orgs", "admin", {"name": "a\x00b", "notification_email": "a@b.co"}),
        ("POST", "/v1/orgs", "admin", {"name": "Org", "notification_email": BAD_TEXT}),
    ],
)
def test_other_writes_reject_nul(client: TestClient, method, path, role, body):
    url = path.format(member=client.seed["member"].uuid)
    response = client.request(method, url, headers=role_headers(client, role), json=body)
    assert response.status_code == 422


def test_email_that_grows_when_lowercased_is_422(client: TestClient):
    body = {"email": "İ" * 240 + "@example.com", "display_name": "X"}
    response = client.post("/v1/users", headers=role_headers(client, "admin"), json=body)
    assert response.status_code == 422
    org = {"name": "Org", "notification_email": body["email"]}
    response = client.post("/v1/orgs", headers=role_headers(client, "admin"), json=org)
    assert response.status_code == 422
