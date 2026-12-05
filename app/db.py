from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings

url = make_url(get_settings().sqlalchemy_url())
# Fail in 2 seconds instead of hanging when PostgreSQL is unreachable. The engine
# connects lazily, on first use, so the app still starts (and /health answers) without it.
connect_args = {"timeout": 2} if url.drivername.startswith("postgresql") else {}
engine = create_async_engine(url, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
