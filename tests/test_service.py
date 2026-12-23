import time

import httpx
import pytest

from key_value.aio.stores.memory import MemoryStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

from garmin_mcp.garmin import (
    TOKEN_PATH,
    AccessToken,
    GarminError,
    GarminService,
    StoreTokenCache,
    TwoLevelTokenCache,
)
from garmin_mcp.store import GarminKeySource

from .conftest import fake_jwt, token_calls

PATH = "/userprofile-service/userprofile/settings"
SECRET = "s" * 32


async def test_exchanges_key_once_and_reuses_token(service, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    data = mocked.get(PATH).respond(json={"ok": True})

    assert await service.get(PATH) == {"ok": True}
    assert await service.get(PATH) == {"ok": True}

    calls = token_calls(mocked)
    assert len(calls) == 1
    assert calls[0].request.headers["Authorization"] == "ApiKey test-key"
    assert data.calls[0].request.headers["Authorization"].startswith("Bearer ")
    assert "test-key" not in data.calls[0].request.headers["Authorization"]


async def test_token_near_expiry_is_renewed(service, mocked):
    mocked.post(TOKEN_PATH).mock(side_effect=[
        httpx.Response(200, text=fake_jwt(time.time() + 600)),  # < 1 h left
        httpx.Response(200, text=fake_jwt()),
    ])
    mocked.get(PATH).respond(json={})
    await service.get(PATH)
    await service.get(PATH)
    assert len(token_calls(mocked)) == 2


async def test_401_triggers_single_refresh_and_retry(service, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).mock(side_effect=[httpx.Response(401), httpx.Response(200, json={"ok": 1})])
    assert await service.get(PATH) == {"ok": 1}
    assert len(token_calls(mocked)) == 2


async def test_persistent_401_is_reported(service, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(401)
    with pytest.raises(GarminError, match="revoked"):
        await service.get(PATH)


async def test_rejected_api_key_has_actionable_message_without_leaking_body(service, mocked):
    mocked.post(TOKEN_PATH).respond(401, text="debug: key=test-key")
    with pytest.raises(GarminError, match="personalApiToken") as exc:
        await service.get(PATH)
    assert "test-key" not in str(exc.value)


async def test_non_jwt_token_response_rejected(service, mocked):
    mocked.post(TOKEN_PATH).respond(text="<html>login</html>")
    with pytest.raises(GarminError, match="unexpected"):
        await service.get(PATH)


async def test_redirects_are_not_followed(service, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(302, headers={"Location": "https://evil.example.com/steal"})
    with pytest.raises(GarminError, match="302"):
        await service.get(PATH)
    assert all("evil" not in str(c.request.url) for c in mocked.calls)


async def test_token_path_cannot_be_requested_via_get(service, mocked):
    with pytest.raises(GarminError):
        await service.get(TOKEN_PATH)
    assert mocked.calls.call_count == 0


async def test_400_mentions_range(service, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(400)
    with pytest.raises(GarminError, match="range"):
        await service.get(PATH)


def test_repr_hides_secrets():
    assert "test-key" not in repr(GarminService("test-key"))
    assert "abc" not in repr(AccessToken("abc.def.ghi", 1.0))
    assert "test-key" not in repr(GarminKeySource(None, "test-key"))


async def test_shared_cache_is_reused_across_instances(mocked):
    shared = MemoryStore()
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(json={})

    def instance():
        return GarminService("test-key", cache=TwoLevelTokenCache(StoreTokenCache(shared)))

    await instance().get(PATH)
    await instance().get(PATH)  # a second "serverless instance" reuses the shared token
    assert len(token_calls(mocked)) == 1


async def test_encrypted_store_hides_token_and_wrong_secret_is_a_miss(mocked):
    raw = MemoryStore()
    jwt = fake_jwt()
    mocked.post(TOKEN_PATH).respond(text=jwt)
    mocked.get(PATH).respond(json={})
    encrypted = FernetEncryptionWrapper(raw, source_material=SECRET, salt="s")
    await GarminService("test-key", cache=StoreTokenCache(encrypted)).get(PATH)

    stored = await raw.get("current", collection=StoreTokenCache.COLLECTION)
    assert stored and jwt not in repr(stored)

    other = FernetEncryptionWrapper(raw, source_material="o" * 32, salt="s", raise_on_decryption_error=False)
    assert await StoreTokenCache(other).load() is None


async def test_key_change_invalidates_cached_token(mocked):
    store = MemoryStore()
    keys = GarminKeySource(store, None)
    await keys.set("key-one")
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(json={})
    svc = GarminService(keys, cache=StoreTokenCache(store))
    await svc.get(PATH)
    await keys.set("key-two")
    await svc.get(PATH)
    calls = token_calls(mocked)
    assert [c.request.headers["Authorization"] for c in calls] == ["ApiKey key-one", "ApiKey key-two"]


async def test_store_outage_falls_back_to_exchange(mocked):
    class Broken(MemoryStore):
        async def get(self, *a, **k):
            raise ConnectionError

        async def put(self, *a, **k):
            raise ConnectionError

    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get(PATH).respond(json={"ok": 1})
    svc = GarminService("test-key", cache=StoreTokenCache(Broken()))
    assert await svc.get(PATH) == {"ok": 1}


async def test_missing_key_has_actionable_message(mocked):
    with pytest.raises(GarminError, match="login page"):
        await GarminService(GarminKeySource(MemoryStore(), None)).get(PATH)
