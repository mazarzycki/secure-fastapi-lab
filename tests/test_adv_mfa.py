import time

import pyotp

from app.advanced.mfa import (new_recovery_codes, new_totp_secret, provisioning_uri,
                              use_recovery_code, verify_totp)


async def test_totp_flow_and_replay(redis):
    secret = new_totp_secret()
    assert len(secret) == 32
    uri = provisioning_uri(secret, "alice@example.com")
    assert uri.startswith("otpauth://totp/Marketplace:alice%40example.com?secret=")

    now = time.time()
    code = pyotp.TOTP(secret).at(now)
    assert await verify_totp(redis, 1, secret, code, now=now)
    assert not await verify_totp(redis, 1, secret, code, now=now)        # replay rejected
    assert not await verify_totp(redis, 1, secret, "000000" if code != "000000" else "111111", now=now)
    assert not await verify_totp(redis, 1, secret, "12345a", now=now)


async def test_totp_tolerates_small_clock_drift(redis):
    secret = new_totp_secret()
    now = time.time()
    previous_code = pyotp.TOTP(secret).at(now - 30)
    assert await verify_totp(redis, 2, secret, previous_code, now=now)
    old_code = pyotp.TOTP(secret).at(now - 120)
    assert not await verify_totp(redis, 2, secret, old_code, now=now)


def test_recovery_codes_are_single_use():
    codes, hashes = new_recovery_codes(3)
    assert all(len(c) == 17 and c[8] == "-" for c in codes)
    remaining = use_recovery_code(codes[1].upper(), hashes)
    assert remaining is not None and len(remaining) == 2
    assert use_recovery_code(codes[1], remaining) is None                # already used
    assert use_recovery_code("not-a-real-code", remaining) is None


def test_mfa_pending_token_is_not_an_access_token():
    import jwt
    import pytest

    from app.advanced.mfa import create_mfa_pending_token, decode_mfa_pending_token
    from app.security.tokens import create_access_token, decode_access_token

    pending = create_mfa_pending_token(7)
    assert decode_mfa_pending_token(pending)["sub"] == "7"
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(pending)                     # can't skip step 2
    access, _ = create_access_token(7, "buyer")
    with pytest.raises(jwt.InvalidTokenError):
        decode_mfa_pending_token(access)
