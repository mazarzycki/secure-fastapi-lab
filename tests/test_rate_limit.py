import fakeredis
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.main import app
from app.security.rate_limit import fixed_window_hit
from tests.conftest import login


async def test_fixed_window(redis):
    results = [await fixed_window_hit(redis, "rl:test", limit=3, window_seconds=60) for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert 0 < await redis.ttl("rl:test") <= 60


async def test_orders_limited_per_user(client, users):
    alice = await login(client, "alice@example.com", "alice-password-123")
    bob = await login(client, "bob@example.com", "bob-password-1234")
    body = {"product_id": users["products"][0].id, "quantity": 1, "shipping_address": "1 Main Street"}
    codes = [(await client.post("/orders", headers=alice, json=body)).status_code for _ in range(11)]
    assert codes[:5] == [201] * 5 and codes[5:10] == [409] * 5 and codes[10] == 429
    # bob has his own budget
    assert (await client.post("/orders", headers=bob, json=body)).status_code == 409


async def test_redis_down_fails_open_for_search_closed_for_login(client, users):
    server = fakeredis.FakeServer()
    server.connected = False
    app.state.redis = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    assert (await client.get("/products")).status_code == 200            # fail open
    r = await client.post("/auth/login", json={"email": "a@b.c", "password": "x" * 15})
    assert r.status_code == 503                                           # fail closed


def test_slowapi_snippet():
    limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")
    demo = FastAPI()
    demo.state.limiter = limiter
    demo.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    @demo.get("/products/search")
    @limiter.limit("3/minute")
    async def search(request: Request, q: str = ""):
        return {"q": q}

    c = TestClient(demo)
    assert [c.get("/products/search").status_code for _ in range(4)] == [200, 200, 200, 429]
