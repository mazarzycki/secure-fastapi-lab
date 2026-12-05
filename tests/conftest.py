"""Test setup.

By default: SQLite + fakeredis, so `pytest` works with nothing installed.
With real services (CI, or `make test` after `docker compose up`):
    TEST_DATABASE_URL=postgresql+asyncpg://...   TEST_REDIS_URL=redis://...
"""
import os

os.environ["ENV"] = "test"
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-characters-long"
os.environ["WEBHOOK_SECRET"] = "whsec_test_secret"
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///./test.db")
os.environ["CORS_ORIGINS"] = '["https://shop.example.com"]'

import fakeredis
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlmodel import SQLModel

from app.db import SessionLocal, engine
from app.main import app
from app.models import Product, User
from app.security.passwords import hash_password

USING_POSTGRES = os.environ["DATABASE_URL"].startswith("postgresql")
needs_postgres = pytest.mark.skipif(not USING_POSTGRES, reason="needs PostgreSQL (TEST_DATABASE_URL)")


@pytest_asyncio.fixture
async def redis():
    url = os.environ.get("TEST_REDIS_URL")
    r = Redis.from_url(url, decode_responses=True) if url else fakeredis.aioredis.FakeRedis(decode_responses=True)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest_asyncio.fixture
async def client(redis):
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.drop_all)
        await conn.run_sync(SQLModel.metadata.create_all)
    app.state.redis = redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await engine.dispose()             # connections belong to this test's event loop


@pytest_asyncio.fixture
async def users(client):
    async with SessionLocal() as s:
        alice = User(email="alice@example.com", password_hash=hash_password("alice-password-123"))
        bob = User(email="bob@example.com", password_hash=hash_password("bob-password-1234"))
        seller = User(email="sam@example.com", role="seller",
                      password_hash=hash_password("seller-password-12"))
        admin = User(email="ada@example.com", role="admin",
                     password_hash=hash_password("admin-password-123"))
        s.add_all([alice, bob, seller, admin])
        await s.commit()
        p1 = Product(seller_id=seller.id, name="Desk lamp", price_cents=2500, stock=5)
        p2 = Product(seller_id=seller.id, name="100% cotton shirt", price_cents=1500, stock=5)
        p3 = Product(seller_id=seller.id, name="Office chair", price_cents=9900, stock=1)
        s.add_all([p1, p2, p3])
        await s.commit()
        return {"alice": alice, "bob": bob, "seller": seller, "admin": admin,
                "products": [p1, p2, p3]}


async def login(client, email, password):
    r = await client.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
