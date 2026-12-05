from app.advanced.incident import revoke_all_refresh_tokens
from app.security.tokens import RefreshTokenError, issue_refresh_token, rotate_refresh_token


async def test_kill_switch_ends_all_sessions(redis):
    tokens = [await issue_refresh_token(redis, user_id) for user_id in (1, 2, 3)]
    await redis.set("rl:search:1.2.3.4", 5)                       # unrelated keys survive
    assert await revoke_all_refresh_tokens(redis) == 3
    for t in tokens:
        try:
            await rotate_refresh_token(redis, t)
            raise AssertionError("token still works")
        except RefreshTokenError:
            pass
    assert await redis.get("rl:search:1.2.3.4") == "5"
