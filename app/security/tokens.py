import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from redis.asyncio import Redis

from app.config import get_settings

LEEWAY_SECONDS = 10   # clock skew tolerated when checking exp/nbf/iat


# ---------- access tokens: short-lived, stateless JWTs ----------

def create_access_token(user_id: int, role: str) -> tuple[str, dict]:
    s = get_settings()
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "role": role,
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=s.access_token_minutes),
        "jti": uuid.uuid4().hex,      # unique ID, lets us revoke one token
        "typ": "access",
    }
    token = jwt.encode(claims, s.jwt_secret.get_secret_value(), algorithm=s.jwt_algorithm)
    return token, claims


def decode_access_token(token: str) -> dict:
    s = get_settings()
    claims = jwt.decode(
        token,
        s.jwt_secret.get_secret_value(),
        algorithms=[s.jwt_algorithm],          # fixed list, never read from the token header
        audience=s.jwt_audience,
        issuer=s.jwt_issuer,
        options={"require": ["exp", "iat", "nbf", "sub", "iss", "aud", "jti"]},
        leeway=LEEWAY_SECONDS,                 # seconds of clock skew tolerated
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("not an access token")
    return claims


async def revoke_access_token(redis: Redis, claims: dict) -> None:
    """Deny-list one access token for as long as decode_access_token could still accept it.

    That is until exp PLUS the leeway: a deny-list entry that expired at exp would
    leave a window of LEEWAY_SECONDS in which the logged-out token works again.
    """
    remaining = claims["exp"] - datetime.now(timezone.utc).timestamp()
    ttl = int(remaining) + LEEWAY_SECONDS + 1
    if ttl > 0:
        await redis.set(f"revoked_jti:{claims['jti']}", 1, ex=ttl)


async def is_access_token_revoked(redis: Redis, jti: str) -> bool:
    return bool(await redis.exists(f"revoked_jti:{jti}"))


# ---------- refresh tokens: opaque, stored server-side, rotated ----------

class RefreshTokenError(Exception):
    pass


def _digest(token: str) -> str:
    # SHA-256 is fine here: the token is 256 random bits, not a human password
    return hashlib.sha256(token.encode()).hexdigest()


def _refresh_ttl() -> int:
    return int(timedelta(days=get_settings().refresh_token_days).total_seconds())


async def issue_refresh_token(redis: Redis, user_id: int, family: str | None = None) -> str:
    token = secrets.token_urlsafe(32)
    family = family or uuid.uuid4().hex       # one family per login session
    key = f"rt:{_digest(token)}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.hset(key, mapping={"user_id": user_id, "family": family, "used": 0})
        pipe.expire(key, _refresh_ttl())
        await pipe.execute()
    return token


async def revoke_family(redis: Redis, family: str) -> None:
    await redis.set(f"rtf_revoked:{family}", 1, ex=_refresh_ttl())


async def rotate_refresh_token(redis: Redis, token: str) -> tuple[int, str]:
    """Exchange a refresh token for a new one. Detects reuse of an old token."""
    key = f"rt:{_digest(token)}"
    data = await redis.hgetall(key)
    if not data:
        raise RefreshTokenError("unknown or expired refresh token")

    family = data["family"]
    if await redis.exists(f"rtf_revoked:{family}"):
        raise RefreshTokenError("session revoked")

    # HINCRBY is atomic: of two concurrent requests, only one sees 1
    if await redis.hincrby(key, "used", 1) > 1:
        await revoke_family(redis, family)   # someone replayed an old token
        raise RefreshTokenError("refresh token reuse detected")

    user_id = int(data["user_id"])
    return user_id, await issue_refresh_token(redis, user_id, family)


async def revoke_refresh_token(redis: Redis, token: str) -> None:
    data = await redis.hgetall(f"rt:{_digest(token)}")
    if data:
        await revoke_family(redis, data["family"])
