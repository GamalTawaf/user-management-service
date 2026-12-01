"""Run demo.sh as a reviewer would, against a real server and scratch database."""

from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import sys
import threading

import pytest
from app.config import settings

from tests.scratch_db import ROOT, alembic, scratch_database

DEMO_TOOLS = ("awk", "bash", "cat", "curl", "date", "dirname", "env", "seq", "sleep", "tee", "uv")


@pytest.fixture
def scratch_url():
    with scratch_database() as url:
        yield url


class _Mailbox(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"[]")

    def log_message(self, *_a):
        pass


def test_demo_runs_twice_without_bare_python(scratch_url, tmp_path):
    alembic(scratch_url, "upgrade", "head")
    for tool in DEMO_TOOLS:
        found = shutil.which(tool)
        assert found, f"{tool} is required to run the demo"
        (tmp_path / tool).symlink_to(found)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    mailbox = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Mailbox)
    threading.Thread(target=mailbox.serve_forever, daemon=True).start()
    env = {
        **os.environ,
        "DATABASE_URL": scratch_url,
        "JWT_SECRET": settings.jwt_secret,
        "API_URL": f"http://127.0.0.1:{port}",
        "MAIL_URL": f"http://127.0.0.1:{mailbox.server_port}",
        "RATE_LIMIT_ENABLED": "false",
        "UV_NO_SYNC": "1",
    }
    server = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)]
    api = subprocess.Popen(
        server, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        for run in (1, 2):
            demo = subprocess.run(
                [str(ROOT / "scripts/demo.sh")],
                env={**env, "PATH": str(tmp_path)},
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert demo.returncode == 0, f"run {run}: {demo.stdout[-400:]} {demo.stderr[-400:]}"
            assert "demo complete" in demo.stdout
    finally:
        api.terminate()
        api.wait(timeout=20)
        mailbox.shutdown()
        mailbox.server_close()
