"""Keyset pagination over rows that share a timestamp."""

import uuid
from datetime import UTC, datetime, timedelta

from app.identity.models import User, UserRole, UserStatus
from fastapi.testclient import TestClient

from tests.conftest import role_headers


def test_pages_cover_every_user_once_newest_first(client: TestClient, db):
    base = datetime(2030, 1, 1, tzinfo=UTC)
    offsets = [0, 1, 1, 1, 1, 2]
    for i, offset in enumerate(offsets):
        db.add(
            User(
                uuid=uuid.uuid4(),
                email=f"page{i}@example.com",
                display_name="P",
                role=UserRole.member,
                status=UserStatus.active,
                created_at=base + timedelta(seconds=offset),
            )
        )
    db.flush()
    headers = role_headers(client, "admin")
    everyone = client.get("/v1/users?limit=100", headers=headers).json()
    expected = sorted(everyone, key=sort_key, reverse=True)
    assert everyone == expected
    for size in (1, 2, 3):
        seen, after = [], ""
        while True:
            page = client.get(f"/v1/users?limit={size}{after}", headers=headers).json()
            if not page:
                break
            seen += page
            after = f"&after={page[-1]['uuid']}"
            assert len(seen) <= len(expected)
        assert seen == expected


def sort_key(user: dict):
    return user["created_at"], uuid.UUID(user["uuid"])


def test_unknown_cursor_is_an_error_not_an_empty_page(client: TestClient):
    path = f"/v1/users?after={uuid.uuid4()}"
    response = client.get(path, headers=role_headers(client, "admin"))
    assert response.status_code == 422
    assert response.json()["errors"][0]["error_code"] == "invalid_cursor"
