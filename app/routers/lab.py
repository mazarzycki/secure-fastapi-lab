"""Networking-lab endpoints: each one makes a single network behaviour observable.

See docs/homelab_networking_plan.md, section 10. They sit beside the marketplace API
and share its database, Redis, auth and rate-limiting code.
"""
import asyncio
import time

from fastapi import APIRouter, HTTPException, Query, Request, status
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import SessionDep
from app.redis_client import RedisDep
from app.security.deps import CurrentUser
from app.security.rate_limit import client_ip, fixed_window_hit

router = APIRouter(tags=["lab"])


@router.get("/health")
async def health():
    """Liveness only. Never touches PostgreSQL or Redis, so it answers during the drills."""
    return {"status": "ok"}


@router.get("/protected")
async def protected(user: CurrentUser):
    """JWT check: 401 without a valid token from POST /auth/login."""
    return {"user_id": user.id, "role": user.role}


@router.get("/db-check")
async def db_check(session: SessionDep):
    try:
        await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        # The error CLASS only: messages can contain hostnames, users or connection strings
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            {"database": "error", "error": type(exc).__name__}) from None
    return {"database": "ok"}


@router.get("/cache-check")
async def cache_check(redis: RedisDep):
    try:
        await redis.ping()
    except (RedisError, OSError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            {"cache": "error", "error": type(exc).__name__}) from None
    return {"cache": "ok"}


@router.get("/limited")
async def limited(request: Request, redis: RedisDep):
    """Fixed window per client IP. request.client.host is only the real client when
    Uvicorn trusts the proxy (FORWARDED_ALLOW_IPS); the app never reads X-Forwarded-For."""
    s = get_settings()
    client = client_ip(request)
    window = int(time.time() // s.rate_window_seconds)
    try:
        allowed = await fixed_window_hit(redis, f"rl:{client}:{window}",
                                         s.rate_limit, s.rate_window_seconds)
    except (RedisError, OSError):
        # Fail closed: no Redis, no proof the client is under the limit.
        # Many production systems fail open instead, to protect availability (Part 7.5).
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Rate limiter unavailable") from None
    if not allowed:
        retry_after = s.rate_window_seconds - int(time.time()) % s.rate_window_seconds
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests",
                            headers={"Retry-After": str(max(retry_after, 1))})
    return {"client": client, "window": window}


# Lab-only: registered only when ENABLE_DEBUG_ROUTES=true (see app/main.py).
debug_router = APIRouter(tags=["lab-debug"])


@debug_router.get("/debug/request")
async def debug_request(request: Request):
    """What the app believes about the caller after Uvicorn's proxy-header handling."""
    return {"client_host": request.client.host if request.client else None,
            "scheme": request.url.scheme, "host": request.headers.get("host")}


@debug_router.get("/slow")
async def slow(seconds: float = Query(1.0, ge=0)):
    """Waits, capped at SLOW_MAX_SECONDS. asyncio.sleep, never time.sleep: a blocking
    sleep would stall every other request on this worker and spoil the timeout drills."""
    waited = min(seconds, get_settings().slow_max_seconds)
    await asyncio.sleep(waited)
    return {"slept": waited}
