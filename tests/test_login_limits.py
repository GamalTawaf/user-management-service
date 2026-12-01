import pytest
from app.identity import service
from app.identity.passwords import verify_password
from app.rate_limit import login as login_limit
from fastapi.testclient import TestClient

from tests.conftest import SEED_PASSWORD

IP_CAP = login_limit.IP_CAPACITY
ACCOUNT_CAP = login_limit.ACCOUNT_CAPACITY


def attempt(client: TestClient, email: str, password: str = "wrong-password"):
    return client.post("/v1/auth/login", json={"email": email, "password": password})


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    def _never(_password, _hash):
        return False

    monkeypatch.setattr(service, "verify_password", _never)


def test_account_is_limited_whatever_the_spelling(client: TestClient):
    codes = {
        attempt(client, email).status_code
        for _ in range(ACCOUNT_CAP // 2)
        for email in ("member@example.com", " MEMBER@example.com ")
    }
    assert codes == {401}
    blocked = attempt(client, "member@example.com")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1
    assert blocked.json()["detail"] == "Too many login attempts"


def test_other_accounts_are_unaffected(client: TestClient):
    for _ in range(ACCOUNT_CAP + 1):
        attempt(client, "member@example.com")
    assert attempt(client, "admin@example.com").status_code == 401


def test_one_ip_cannot_spray_many_accounts(client: TestClient):
    codes = [attempt(client, f"u{i}@example.com").status_code for i in range(IP_CAP + 1)]
    assert codes == [401] * IP_CAP + [429]


def test_unknown_account_is_limited_like_a_real_one(client: TestClient):
    codes = [attempt(client, "nobody@example.com").status_code for _ in range(ACCOUNT_CAP + 1)]
    assert codes[-1] == 429


def test_disabled_limiter_allows_everything(client: TestClient, monkeypatch):
    monkeypatch.setattr(login_limit.settings, "rate_limit_enabled", False)
    codes = {attempt(client, "member@example.com").status_code for _ in range(ACCOUNT_CAP + 2)}
    assert codes == {401}


@pytest.mark.parametrize("email", ["nobody@example.com", "invited@example.com"])
def test_password_is_always_verified_so_timing_hides_account_existence(
    client: TestClient, monkeypatch, email: str
):
    checked = []

    def _spy(password, password_hash):
        checked.append(password_hash)
        return verify_password(password, password_hash)

    monkeypatch.setattr(service, "verify_password", _spy)
    assert attempt(client, email, SEED_PASSWORD).status_code == 401
    assert len(checked) == 1
    assert checked[0].startswith("$2b$12$")
