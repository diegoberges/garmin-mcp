import base64
import json
import time

import httpx
import pytest
import respx

from garmin_mcp.garmin import BASE_URL, TOKEN_PATH, GarminService, MemoryTokenCache

BASE = BASE_URL
TOKEN_URL = f"{BASE}{TOKEN_PATH}"


def fake_jwt(exp: float | None = None) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'none'})}.{b64({'exp': exp or time.time() + 86400})}.sig"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "BASE_URL",
        "OWNER_PASSWORD",
        "ALLOWED_REDIRECT_HOSTS",
        "JWT_SIGNING_KEY",
        "REDIS_URL",
        "KV_URL",
        "VERCEL",
        "TIMEZONE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "test-key")


@pytest.fixture
def mocked():
    with respx.mock(base_url=BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def service():
    return GarminService("test-key", cache=MemoryTokenCache())


def token_calls(router):
    return [c for c in router.calls if str(c.request.url) == TOKEN_URL]


def data_calls(router):
    return [str(c.request.url) for c in router.calls if str(c.request.url) != TOKEN_URL]


__all__ = ["httpx", "fake_jwt", "token_calls", "data_calls", "TOKEN_URL", "BASE"]
