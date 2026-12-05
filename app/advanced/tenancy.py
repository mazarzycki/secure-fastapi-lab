from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def set_tenant(session: AsyncSession, tenant_id: int) -> None:
    # SET LOCAL can't take a bound parameter, set_config can. The third argument
    # (true) means "only until this transaction ends", so the value never leaks to the
    # next request that borrows this pooled connection.
    await session.execute(text("SELECT set_config('app.tenant_id', :tid, true)"),
                          {"tid": str(int(tenant_id))})


def tenant_session_factory(sessionmaker: async_sessionmaker):
    async def tenant_session(tenant_id: int) -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session, session.begin():   # one transaction per request
            await set_tenant(session, tenant_id)
            yield session
    return tenant_session

# In the app:  async def get_db(user: CurrentUser): async for s in tenant_session(user.tenant_id): yield s
