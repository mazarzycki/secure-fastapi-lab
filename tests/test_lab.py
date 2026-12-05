"""The networking-lab endpoints (docs/homelab_networking_plan.md, section 10)."""
import fakeredis
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.main import app, create_app
from tests.conftest import login


@pytest.fixture
def lab_settings(monkeypatch):
    """Apply env changes, rebuild settings, restore afterwards."""
    def apply(**env):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
    yield apply
    get_settings.cache_clear()


async def test_health_needs_no_dependencies(client):
    broken = fakeredis.FakeServer()
    broken.connected = False
    app.state.redis = fakeredis.aioredis.FakeRedis(server=broken, decode_responses=True)
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_protected_requires_a_token(client, users):
    assert (await client.get("/protected")).status_code == 401
    alice = await login(client, "alice@example.com", "alice-password-123")
    r = await client.get("/protected", headers=alice)
    assert r.status_code == 200 and r.json() == {"user_id": users["alice"].id, "role": "buyer"}


async def test_db_check_reports_the_error_class_only(client, monkeypatch):
    assert (await client.get("/db-check")).json() == {"database": "ok"}

    async def refuse(self, *args, **kwargs):
        raise OSError("connect to db:5432 as app with password s3cr3t failed")

    monkeypatch.setattr(AsyncSession, "execute", refuse)
    r = await client.get("/db-check")
    assert r.status_code == 503
    assert r.json() == {"detail": {"database": "error", "error": "OSError"}}
    assert "s3cr3t" not in r.text and "5432" not in r.text


async def test_cache_check(client):
    assert (await client.get("/cache-check")).json() == {"cache": "ok"}
    broken = fakeredis.FakeServer()
    broken.connected = False
    app.state.redis = fakeredis.aioredis.FakeRedis(server=broken, decode_responses=True)
    r = await client.get("/cache-check")
    assert r.status_code == 503 and r.json()["detail"] == {"cache": "error", "error": "ConnectionError"}


async def test_limited_counts_per_client_and_fails_closed(client, lab_settings):
    lab_settings(RATE_LIMIT="3", RATE_WINDOW_SECONDS="60")
    codes = [(await client.get("/limited")).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    r = await client.get("/limited")
    assert 1 <= int(r.headers["Retry-After"]) <= 60

    broken = fakeredis.FakeServer()
    broken.connected = False
    app.state.redis = fakeredis.aioredis.FakeRedis(server=broken, decode_responses=True)
    assert (await client.get("/limited")).status_code == 503        # no Redis, no pass


async def test_debug_routes_exist_only_when_enabled(redis, lab_settings):
    default = create_app()
    default.state.redis = redis
    async with AsyncClient(transport=ASGITransport(app=default), base_url="http://test") as c:
        assert (await c.get("/debug/request")).status_code == 404
        assert (await c.get("/slow", params={"seconds": 0})).status_code == 404

    lab_settings(ENABLE_DEBUG_ROUTES="true", SLOW_MAX_SECONDS="0.05")
    lab_app = create_app()
    lab_app.state.redis = redis
    transport = ASGITransport(app=lab_app, client=("172.30.20.5", 51000))
    async with AsyncClient(transport=transport, base_url="http://api.lab.test") as c:
        r = await c.get("/debug/request", headers={"X-Forwarded-For": "6.6.6.6"})
        # The app reports the TCP peer; only Uvicorn may turn X-Forwarded-For into client.host
        assert r.json() == {"client_host": "172.30.20.5", "scheme": "http", "host": "api.lab.test"}
        assert (await c.get("/slow", params={"seconds": 99})).json() == {"slept": 0.05}
        assert (await c.get("/slow", params={"seconds": -1})).status_code == 422
