import asyncio

import pytest
from fastapi import HTTPException

from app.advanced.limits import PLANS, TokenBucket, enforce_plan


async def test_token_bucket_burst_then_refill(redis):
    bucket = TokenBucket(capacity=5, refill_per_second=10)
    for _ in range(5):
        await bucket.take(redis, "tb:alice")                 # a burst of 5 is fine
    with pytest.raises(HTTPException) as exc:
        await bucket.take(redis, "tb:alice")
    assert exc.value.status_code == 429 and exc.value.headers["Retry-After"] == "1"
    await asyncio.sleep(0.25)                                # ~2.5 tokens refill
    await bucket.take(redis, "tb:alice")
    await bucket.take(redis, "tb:alice")


async def test_costly_requests_use_more_tokens(redis):
    bucket = TokenBucket(capacity=10, refill_per_second=1)
    await bucket.take(redis, "tb:bob", cost=5)
    await bucket.take(redis, "tb:bob", cost=5)
    with pytest.raises(HTTPException):
        await bucket.take(redis, "tb:bob", cost=1)


async def test_shadow_mode_logs_instead_of_blocking(redis, caplog):
    bucket = TokenBucket(capacity=1, refill_per_second=0.01, enforce=False)
    await bucket.take(redis, "tb:shadow")
    await bucket.take(redis, "tb:shadow")                    # would block, but doesn't
    assert "WOULD block" in caplog.text


async def test_monthly_quota(redis, monkeypatch):
    monkeypatch.setitem(PLANS, "tiny", {"capacity": 100, "per_second": 100, "monthly": 3})
    assert await enforce_plan(redis, "k1", "tiny", "GET /products") == 2
    await enforce_plan(redis, "k1", "tiny", "GET /products")
    await enforce_plan(redis, "k1", "tiny", "GET /products")
    with pytest.raises(HTTPException) as exc:
        await enforce_plan(redis, "k1", "tiny", "GET /products")
    assert exc.value.detail == "Monthly quota exceeded"
