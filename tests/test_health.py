import secrets
from unittest.mock import MagicMock

import pytest
from app.config import Settings, settings
from fastapi.testclient import TestClient


def test_health(client: TestClient):
    response = client.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready(client: TestClient):
    response = client.get("/v1/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"] == "ok"


def test_ready_with_redis_ok(client: TestClient, monkeypatch):
    fake_client = MagicMock()
    fake_client.ping.return_value = True

    def _from_url(*_a, **_k):
        return fake_client

    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr("redis.from_url", _from_url)
    response = client.get("/v1/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["redis"] == "ok"
    fake_client.close.assert_called_once()


def test_ready_redis_down(client: TestClient, monkeypatch):
    fake_client = MagicMock()
    fake_client.ping.side_effect = OSError("down")

    def _from_url(*_a, **_k):
        return fake_client

    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr("redis.from_url", _from_url)
    response = client.get("/v1/ready")
    assert response.status_code == 503


def test_ready_database_down(client: TestClient, monkeypatch):
    class _Boom:
        def __enter__(self):
            raise OSError("db down")

        def __exit__(self, *args):
            return False

    def _connect():
        return _Boom()

    monkeypatch.setattr("app.main.engine.connect", _connect)
    response = client.get("/v1/ready")
    assert response.status_code == 503


def test_jwt_secret_guard_rejects_short_secret():
    short = Settings(jwt_secret="too-short", allow_insecure_defaults=False)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        short.validate_security()


def test_jwt_secret_guard_allows_insecure_override():
    short = Settings(jwt_secret="x", allow_insecure_defaults=True)
    short.validate_security()


def test_jwt_secret_guard_accepts_long_secret():
    Settings(
        jwt_secret=secrets.token_hex(32),
        allow_insecure_defaults=False,
    ).validate_security()


@pytest.mark.parametrize("allow_insecure", [False, True])
def test_jwt_secret_has_no_default(monkeypatch, allow_insecure: bool):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    unset = Settings(_env_file=None, allow_insecure_defaults=allow_insecure)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        unset.validate_security()


def test_jwt_secret_guard_rejects_published_demo_secret():
    demo = Settings(jwt_secret="dev-only-change-me-32bytes-min!!", allow_insecure_defaults=False)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        demo.validate_security()


def test_jwt_secret_guard_allows_demo_secret_when_opted_in():
    Settings(
        jwt_secret="dev-only-change-me-32bytes-min!!",
        allow_insecure_defaults=True,
    ).validate_security()


@pytest.mark.parametrize(
    "weak",
    ["test-secret-32-bytes-minimum!!!!", "ci-secret-32-bytes-minimum-key!!", " " * 32, "a" * 40],
)
def test_jwt_secret_guard_rejects_published_and_trivial_secrets(weak: str):
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        Settings(jwt_secret=weak, allow_insecure_defaults=False).validate_security()
