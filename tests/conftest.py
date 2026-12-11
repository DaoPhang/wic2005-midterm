import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# A made-up matric, set unconditionally so tests never see a real one from the shell.
# Lowercase on purpose: the app must uppercase it.
DUMMY_MATRIC = "s2099123x"
os.environ["MATRIC"] = DUMMY_MATRIC

import app as app_module  # noqa: E402  (must import after MATRIC is set)
from variant import variant  # noqa: E402


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Every test: fake clock, fresh state, rate limit effectively off (rate tests turn it on)."""
    fake = FakeClock()
    monkeypatch.setattr(app_module, "clock", fake)
    monkeypatch.setitem(app_module.app.config, "RATE_LIMIT_PER_SECOND", 100_000)
    app_module.reset_state()
    yield fake
    app_module.reset_state()


@pytest.fixture
def rate_limited(monkeypatch):
    monkeypatch.setitem(app_module.app.config, "RATE_LIMIT_PER_SECOND", 10)


@pytest.fixture
def client():
    return app_module.app.test_client()


@pytest.fixture
def v():
    return variant(DUMMY_MATRIC)


@pytest.fixture
def login(client, v):
    def _login():
        r = client.post("/api/v1/auth/login", json={"username": v["username"], "password": v["password"]})
        assert r.status_code == 200, r.get_json()
        return r.get_json()["token"]
    return _login


@pytest.fixture
def auth(login):
    return {"Authorization": f"Bearer {login()}"}
