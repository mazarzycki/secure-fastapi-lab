from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.config import Settings


def make_redis(settings: Settings) -> Redis:
    # 1-second timeouts and no silent retries: a dead Redis gives a fast, visible error,
    # not a request that hangs while the client retries with backoff.
    # redis-py connects on the first command, so the app starts even when Redis is down.
    options = {"decode_responses": True, "socket_connect_timeout": 1, "socket_timeout": 1,
               "retry": Retry(NoBackoff(), retries=0)}
    kwargs = settings.redis_connection_kwargs()
    if "url" in kwargs:
        return Redis.from_url(kwargs["url"], **options)
    return Redis(**kwargs, **options)


async def get_redis(request: Request) -> Redis:
    # created once in the app lifespan
    return request.app.state.redis


RedisDep = Annotated[Redis, Depends(get_redis)]
