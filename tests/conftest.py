"""Test setup: isolated temp databases; a live uvicorn server for integration tests."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="vd_test_"))
os.environ.update(VD_ANALYZE_LIMIT="500", VD_DB_PATH=str(TMP / "unit.db"), VD_UPLOAD_DIR=str(TMP / "uploads_unit"),
                  VD_SECRET_KEY="unit-test-secret", VD_NOTIFY_MODE="test")
os.environ.pop("VD_IMD_FEED_URL", None)


@pytest.fixture(scope="session")
def server():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    env = {**os.environ, "VD_DB_PATH": str(TMP / "server.db"), "VD_UPLOAD_DIR": str(TMP / "uploads_srv"),
           "VD_ADMIN_PASSWORD": "Admin-Test-123", "VD_DEMO_PASSWORD": "Demo@12345"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if requests.get(base + "/api/health", timeout=1).ok:
                break
        except Exception:
            time.sleep(0.5)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield base
    proc.terminate()


class Client:
    def __init__(self, base):
        self.base, self.h = base, {}

    def login(self, email, pw):
        r = requests.post(self.base + "/api/auth/login", json={"email": email, "password": pw})
        assert r.status_code == 200, r.text
        self.h = {"Authorization": "Bearer " + r.json()["token"]}
        return self

    def get(self, p, **kw):
        return requests.get(self.base + p, headers=self.h, **kw)

    def post(self, p, json=None, **kw):
        return requests.post(self.base + p, headers=self.h, json=json, **kw)

    def put(self, p, json=None):
        return requests.put(self.base + p, headers=self.h, json=json)


@pytest.fixture(scope="session")
def anon(server):
    return Client(server)


@pytest.fixture(scope="session")
def admin(server):
    return Client(server).login("admin@vayudrishti.local", "Admin-Test-123")


@pytest.fixture(scope="session")
def met(server):
    return Client(server).login("meteorologist@demo.local", "Demo@12345")


@pytest.fixture(scope="session")
def mgr(server):
    return Client(server).login("manager@demo.local", "Demo@12345")
