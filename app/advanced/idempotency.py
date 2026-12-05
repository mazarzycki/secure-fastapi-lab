import hashlib
import json

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import IdempotencyRecord


def fingerprint(body: dict) -> str:
    # sort_keys: {"a":1,"b":2} and {"b":2,"a":1} are the same request
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


async def find_replay(session: AsyncSession, user_id: int, key: str, fp: str) -> dict | None:
    """The stored response for this user's key, or None if the key is new."""
    record = (await session.scalars(select(IdempotencyRecord).where(
        IdempotencyRecord.user_id == user_id, IdempotencyRecord.key == key))).first()
    if record is None:
        return None
    if record.request_hash != fp:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "Idempotency-Key was already used with a different request")
    return json.loads(record.response)
