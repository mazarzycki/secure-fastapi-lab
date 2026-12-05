"""Runs only when a PostgreSQL test server is available (RLS_DATABASE_URL)."""
import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.advanced.tenancy import set_tenant

URL = os.environ.get("RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs PostgreSQL")


@pytest.fixture
async def sessions():
    engine = create_async_engine(URL, pool_size=1, max_overflow=0)   # ONE pooled connection
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    await engine.dispose()


@pytest.fixture(autouse=True)
async def seed():
    if not URL:
        yield
        return
    owner = create_async_engine(URL.replace("app_rw:rw-pw", "app_owner:owner-pw"))
    async with owner.begin() as conn:
        await conn.execute(text("TRUNCATE invoice"))
        for tenant, customer in [(1, "Acme"), (1, "Acme"), (2, "Globex")]:
            await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
            await conn.execute(text("INSERT INTO invoice (tenant_id, customer, amount_cents) "
                                    "VALUES (:t, :c, 1000)"), {"t": tenant, "c": customer})
    await owner.dispose()
    yield


async def test_rls_isolates_tenants(sessions):
    async with sessions() as s, s.begin():
        await set_tenant(s, 1)
        rows = (await s.execute(text("SELECT customer FROM invoice"))).all()   # no WHERE clause!
        assert [r.customer for r in rows] == ["Acme", "Acme"]


async def test_no_tenant_means_no_rows(sessions):
    async with sessions() as s, s.begin():
        assert (await s.execute(text("SELECT count(*) FROM invoice"))).scalar() == 0


async def test_setting_does_not_leak_to_next_transaction(sessions):
    async with sessions() as s, s.begin():
        await set_tenant(s, 2)
    async with sessions() as s, s.begin():            # same pooled connection, new transaction
        assert (await s.execute(text("SELECT count(*) FROM invoice"))).scalar() == 0


async def test_cannot_write_into_another_tenant(sessions):
    async with sessions() as s:
        with pytest.raises(DBAPIError, match="row-level security"):
            async with s.begin():
                await set_tenant(s, 1)
                await s.execute(text("INSERT INTO invoice (tenant_id, customer, amount_cents) "
                                     "VALUES (2, 'Injected', 1)"))
