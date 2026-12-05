async def revoke_all_refresh_tokens(redis) -> int:
    """Emergency: end every session. Combine with an emergency JWT key rotation (Part 11)."""
    deleted = 0
    # SCAN walks the keyspace in small batches; never use KEYS in production (it blocks Redis)
    async for key in redis.scan_iter(match="rt:*", count=1000):
        deleted += await redis.delete(key)
    return deleted
