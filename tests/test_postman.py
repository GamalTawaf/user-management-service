"""Committed Postman files carry no credentials; tokens come from login."""

import json
import re
from pathlib import Path

import pytest

POSTMAN = Path(__file__).resolve().parents[1] / "postman"
_JWT = re.compile(r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+")


def test_no_jwt_is_committed():
    offenders = [p.name for p in POSTMAN.glob("*.json") if _JWT.search(p.read_text())]
    assert offenders == []


@pytest.mark.parametrize("role", ["admin", "member", "auditor"])
def test_login_request_captures_role_token(role: str):
    path = POSTMAN / "User_Management_API.postman_collection.json"
    items = json.loads(path.read_text())["item"]
    logins = [i for i in items if f"{role}@example.com" in json.dumps(i["request"])]
    assert len(logins) == 1
    script = "\n".join(logins[0]["event"][0]["script"]["exec"])
    assert f"setEnv('{role}_token', body.access_token)" in script
