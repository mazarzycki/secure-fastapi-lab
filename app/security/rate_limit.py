import logging
import math
import uuid
from collections.abc import Callable

from fastapi import HTTPException, Request, Response, status
from redis.exceptions import RedisError

from app.redis_client import RedisDep
from app.security.deps import CurrentUser

log = logging.getLogger("app.rate_limit")

# Sliding-window log, executed atomically inside Redis.
# Uses Redis' own clock (TIME) so app servers with skewed clocks agree.
SLIDING_WINDOW_LUA = """
local key    = KEYS[1]
local window = tonumber(ARGV[1])
local limit  = tonumber(ARGV[2])
local member = ARGV[3]
local t      = redis.call('TIME')
local now    = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count < limit then
  redis.call('ZADD', key, now, member)
  redis.call('PEXPIRE', key, window)
  return {1, limit - count - 1, 0}
end
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
return {0, 0, tonumber(oldest[2]) + window - now}
"""


def client_ip(request: Request) -> str:
    # Correct only if uvicorn runs with --proxy-headers and --forwarded-allow-ips
    # set to your proxy's address. Never parse X-Forwarded-For yourself here.
    return request.client.host if request.client else "unknown"


class RateLimit:
    """FastAPI dependency: Depends(RateLimit(limit=30, window_seconds=60, scope="search"))."""

    def __init__(self, limit: int, window_seconds: int, scope: str,
                 key_func: Callable[[Request], str] = client_ip,
                 fail_closed: bool = False):
        self.limit = limit
        self.window_ms = window_seconds * 1000
        self.scope = scope
        self.key_func = key_func
        self.fail_closed = fail_closed

    async def __call__(self, request: Request, response: Response, redis: RedisDep) -> None:
        key = f"rl:{self.scope}:{self.key_func(request)}"
        script = redis.register_script(SLIDING_WINDOW_LUA)   # EVALSHA with EVAL fallback
        try:
            allowed, remaining, retry_ms = await script(
                keys=[key], args=[self.window_ms, self.limit, uuid.uuid4().hex]
            )
        except RedisError:
            if self.fail_closed:                 # e.g. login, password reset
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                    "Service temporarily unavailable") from None
            log.warning("rate limiter unavailable, allowing request scope=%s", self.scope)
            return                               # fail open: availability wins here
        headers = {"RateLimit-Limit": str(self.limit), "RateLimit-Remaining": str(remaining)}
        if not allowed:
            headers["Retry-After"] = str(max(1, math.ceil(int(retry_ms) / 1000)))
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests",
                                headers=headers)
        response.headers.update(headers)


def per_user_limit(limit: int, window_seconds: int, scope: str):
    """Rate limit keyed on the authenticated user instead of the IP."""
    async def dependency(request: Request, response: Response,
                         redis: RedisDep, user: CurrentUser) -> None:
        limiter = RateLimit(limit, window_seconds, scope, key_func=lambda _: f"user:{user.id}")
        await limiter(request, response, redis)
    return dependency


async def fixed_window_hit(redis, key: str, limit: int, window_seconds: int) -> bool:
    """Simplest correct limiter: True if this request is within the limit."""
    async with redis.pipeline(transaction=True) as pipe:   # MULTI/EXEC: both or neither
        pipe.incr(key)
        pipe.expire(key, window_seconds, nx=True)          # TTL only on the first hit (Redis 7+)
        count, _ = await pipe.execute()
    return count <= limit


# ---------- login throttling: count failures only ----------

class LoginThrottle:
    """Blocks an (account, IP) pair after too many FAILED logins in a window."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 900):
        self.max_failures = max_failures
        self.window = window_seconds

    @staticmethod
    def _key(email: str, ip: str) -> str:
        return f"login_fail:{email.lower()}:{ip}"

    async def check(self, redis, email: str, ip: str) -> None:
        key = self._key(email, ip)
        failures = int(await redis.get(key) or 0)
        if failures >= self.max_failures:
            ttl = await redis.ttl(key)
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many failed attempts. Try again later.",
                headers={"Retry-After": str(max(ttl, 1))},
            )

    async def record_failure(self, redis, email: str, ip: str) -> None:
        key = self._key(email, ip)
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, self.window, nx=True)   # window starts at the first failure
            await pipe.execute()

    async def reset(self, redis, email: str, ip: str) -> None:
        await redis.delete(self._key(email, ip))
