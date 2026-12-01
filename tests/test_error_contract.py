"""Every error is a ProblemBody whose correlation_id equals X-Trace-Id."""

from __future__ import annotations

import asyncio

import pytest
from app.config import settings
from app.main import app
from app.shared.middleware import LimitRequestBodyMiddleware
from app.users import router
from fastapi.testclient import TestClient

from tests.conftest import role_headers


def assert_problem(response, status: int, detail: str) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["detail"] == detail
    assert isinstance(body["errors"], list)
    assert body["correlation_id"] == response.headers["X-Trace-Id"]


@pytest.mark.parametrize(
    ("method", "path", "status", "detail"),
    [
        ("GET", "/v1/nope", 404, "Not Found"),
        ("PUT", "/v1/users", 405, "Method Not Allowed"),
        ("GET", "/v1/me", 401, "Missing bearer token"),
        ("POST", "/v1/auth/login", 422, "Validation failed"),
    ],
)
def test_problem_body(client: TestClient, method: str, path: str, status: int, detail: str):
    assert_problem(client.request(method, path), status, detail)


def test_client_trace_id_is_used_for_domain_errors(client: TestClient):
    headers = {**role_headers(client, "admin"), "X-Trace-Id": "trace-1"}
    bad = client.post("/v1/users", headers=headers, json={"email": "x@y", "display_name": "X"})
    assert_problem(bad, 422, "Validation failed")
    assert bad.headers["X-Trace-Id"] == "trace-1"


def test_unhandled_error_is_a_problem_body(client: TestClient, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(router, "load_user", _boom)
    quiet = TestClient(app, raise_server_exceptions=False)
    response = quiet.get("/v1/me", headers=role_headers(client, "member"))
    assert_problem(response, 500, "Internal server error")
    assert "secret detail" not in response.text


def test_unauthorized_names_its_scheme(client: TestClient):
    assert client.get("/v1/me").headers["WWW-Authenticate"] == "Bearer"


def _chunks(total: int):
    for _ in range(total // 1024):
        yield b" " * 1024
    yield b" " * (total % 1024)


@pytest.mark.parametrize("chunked", [True, False])
@pytest.mark.parametrize(("extra", "status"), [(0, 422), (1, 413)])
def test_body_limit_is_exact(client: TestClient, chunked: bool, extra: int, status: int):
    size = settings.max_request_body_bytes + extra
    content = _chunks(size) if chunked else b" " * size
    headers = {"Content-Type": "application/json"}
    response = client.post("/v1/auth/login", headers=headers, content=content)
    detail = "Request body too large" if status == 413 else "Validation failed"
    assert_problem(response, status, detail)


def test_rate_limited_response_is_a_problem_body():
    from app.rate_limit.bucket import MemoryTokenBucket
    from app.rate_limit.middleware import RateLimitMiddleware
    from app.shared.middleware import TraceIdMiddleware
    from fastapi import FastAPI

    store = MemoryTokenBucket(capacity=0, refill_per_second=0.0)
    limited = RateLimitMiddleware(FastAPI(), store=store, backend_name="memory")
    with TestClient(TraceIdMiddleware(limited)) as blocked:
        assert_problem(blocked.get("/x"), 429, "Rate limit exceeded")


def test_body_limit_replays_body_then_hands_back_the_live_channel():
    incoming = [
        {"type": "http.request", "body": b"a", "more_body": True},
        {"type": "http.request", "body": b"b", "more_body": False},
        {"type": "http.disconnect"},
    ]
    seen = []

    async def _receive():
        return incoming.pop(0)

    async def _app(_scope, receive, _send):
        for _ in range(3):
            message = await receive()
            seen.append((message["type"], message.get("body")))

    limited = LimitRequestBodyMiddleware(_app)
    asyncio.run(limited({"type": "http"}, _receive, None))
    assert seen == [("http.request", b"a"), ("http.request", b"b"), ("http.disconnect", None)]
