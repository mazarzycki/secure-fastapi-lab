import logging
import math
from datetime import datetime, timezone

from fastapi import HTTPException, status

log = logging.getLogger("app.limits")

# Token bucket: the bucket holds up to `capacity` tokens and refills at `rate` tokens per
# second. A request costs `cost` tokens. Runs atomically inside Redis, on Redis' clock.
# Bandit B105 false positive: the name contains "TOKEN", but the value is Lua code.
TOKEN_BUCKET_LUA = """
local capacity = tonumber(ARGV[1])
local rate     = tonumber(ARGV[2])
local cost     = tonumber(ARGV[3])
local t        = redis.call('TIME')
local now      = tonumber(t[1]) + tonumber(t[2]) / 1000000

local saved  = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(saved[1]) or capacity        -- a new client starts with a full bucket
local ts     = tonumber(saved[2]) or now
tokens = math.min(capacity, tokens + (now - ts) * rate)   -- refill for the time that passed

local allowed, wait = 0, 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  wait = (cost - tokens) / rate                       -- seconds until enough tokens exist
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate) + 1)
return {allowed, tostring(tokens), tostring(wait)}
"""  # nosec B105  # noqa: S105


class TokenBucket:
    def __init__(self, capacity: int, refill_per_second: float, enforce: bool = True):
        self.capacity = capacity
        self.rate = refill_per_second
        self.enforce = enforce            # False = "shadow mode": log, don't block

    async def take(self, redis, key: str, cost: int = 1) -> None:
        script = redis.register_script(TOKEN_BUCKET_LUA)
        allowed, tokens, wait = await script(keys=[key], args=[self.capacity, self.rate, cost])
        if allowed:
            return
        if not self.enforce:
            log.warning("rate limit WOULD block key=%s cost=%s", key, cost)
            return
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests",
                            headers={"Retry-After": str(max(1, math.ceil(float(wait))))})


# Plans for API-key customers: a short-term bucket AND a monthly quota
PLANS = {
    "free": {"capacity": 10, "per_second": 1, "monthly": 10_000},
    "pro": {"capacity": 100, "per_second": 20, "monthly": 1_000_000},
}
ENDPOINT_COST = {"GET /products": 1, "GET /products/search": 5, "POST /exports": 50}


async def enforce_plan(redis, api_key_id: str, plan: str, endpoint: str) -> int:
    """Return the requests left this month; raise 429 when the bucket or quota is exhausted."""
    limits, cost = PLANS[plan], ENDPOINT_COST.get(endpoint, 1)
    # {...} is a Redis Cluster "hash tag": both keys land on the same shard
    await TokenBucket(limits["capacity"], limits["per_second"]).take(
        redis, f"{{key:{api_key_id}}}:bucket", cost)

    month = datetime.now(timezone.utc).strftime("%Y-%m")
    quota_key = f"{{key:{api_key_id}}}:quota:{month}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incrby(quota_key, cost)
        pipe.expire(quota_key, 40 * 24 * 3600, nx=True)      # old months clean themselves up
        used, _ = await pipe.execute()
    if used > limits["monthly"]:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Monthly quota exceeded",
                            headers={"Retry-After": str(seconds_until_next_month())})
    return limits["monthly"] - used


def seconds_until_next_month() -> int:
    now = datetime.now(timezone.utc)
    nxt = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=timezone.utc)
    return int((nxt - now).total_seconds())
