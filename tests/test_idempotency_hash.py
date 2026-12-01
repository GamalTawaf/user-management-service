import hashlib
import hmac
import json

from app.config import settings
from app.users.idempotency import IdempotencyRecord, body_hash
from app.users.schemas import CreateUserIn
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.conftest import role_headers


def test_stored_hash_is_not_guessable_from_the_body(client: TestClient, db: Session):
    body = CreateUserIn(email="idem@example.com", display_name="I", password="password12345")
    payload = body.model_dump(mode="json")
    headers = {**role_headers(client, "admin"), "Idempotency-Key": "k"}
    assert client.post("/v1/users", headers=headers, json=payload).status_code == 201
    stored = db.scalar(select(IdempotencyRecord.request_hash))
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    assert stored != hashlib.sha256(canonical.encode()).hexdigest()


def test_hash_depends_on_server_secret(monkeypatch):
    body = CreateUserIn(email="idem@example.com", display_name="I", password="password12345")
    before = body_hash(body)
    monkeypatch.setattr(settings, "jwt_secret", "another-secret-of-32-characters!")
    assert body_hash(body) != before


def test_hash_is_pinned_to_canonical_json_and_domain_prefix(monkeypatch):
    # A change here silently turns every stored key's retry into a 409.
    monkeypatch.setattr(settings, "jwt_secret", "k" * 32)
    body = CreateUserIn(email="idem@example.com", display_name="I")
    canonical = (
        b'{"display_name":"I","email":"idem@example.com","org_id":null,'
        b'"password":null,"role":"member","status":"invited"}'
    )
    expected = hmac.new(b"k" * 32, b"idempotency:" + canonical, hashlib.sha256).hexdigest()
    assert body_hash(body) == expected
