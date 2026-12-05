import hashlib
import hmac
import secrets
import time
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.redis_client import RedisDep

MAX_SKEW = 300                                   # seconds a signed request stays valid
# One secret per calling service, from the secret manager. Never shared between services.
SERVICE_KEYS: dict[str, bytes] = {}


def canonical(method: str, path_and_query: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    # Everything that matters goes into the signature: change any part and it no longer matches
    return "\n".join([method.upper(), path_and_query, timestamp, nonce,
                      hashlib.sha256(body).hexdigest()]).encode()


def sign_request(method: str, path_and_query: str, body: bytes, key_id: str, secret: bytes) -> dict:
    """Called by the CALLING service before it sends a request."""
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    sig = hmac.new(secret, canonical(method, path_and_query, ts, nonce, body), hashlib.sha256).hexdigest()
    return {"X-Key-Id": key_id, "X-Timestamp": ts, "X-Nonce": nonce, "X-Signature": sig}


async def verify_service_request(request: Request, redis: RedisDep) -> str:
    """Dependency for the RECEIVING service. Returns the name of the calling service."""
    h = request.headers
    key_id, ts, nonce, sig = (h.get("x-key-id"), h.get("x-timestamp"),
                              h.get("x-nonce"), h.get("x-signature"))
    secret = SERVICE_KEYS.get(key_id or "")
    if not (secret and ts and nonce and sig and ts.isdigit()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or unknown signature")
    if abs(time.time() - int(ts)) > MAX_SKEW:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Request expired")

    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    expected = hmac.new(secret, canonical(request.method, path, ts, nonce, await request.body()),
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad signature")

    # A nonce may be used once: a recorded request can't be replayed within the window
    if not await redis.set(f"nonce:{key_id}:{nonce}", 1, nx=True, ex=2 * MAX_SKEW):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Replayed request")
    return key_id


CallingService = Annotated[str, Depends(verify_service_request)]
