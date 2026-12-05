from datetime import datetime, timedelta, timezone

import jwt
import pytest
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.config import get_settings
from app.security.passwords import hash_password, verify_password
from app.security.tokens import create_access_token, decode_access_token
from tests.conftest import login


def test_password_hash_is_argon2id_and_salted():
    h1, h2 = hash_password("same-password-123"), hash_password("same-password-123")
    assert h1.startswith("$argon2id$")
    assert h1 != h2                                   # random salt per hash
    assert verify_password("same-password-123", h1)[0]
    assert not verify_password("wrong-password-123", h1)[0]


def test_outdated_hash_is_upgraded_on_login():
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=8192),)).hash("pw-123456789012")
    valid, new_hash = verify_password("pw-123456789012", weak)
    assert valid and new_hash is not None and new_hash != weak


def test_jwt_rejects_alg_none_tampering_and_wrong_audience():
    token, claims = create_access_token(1, "buyer")
    assert decode_access_token(token)["sub"] == "1"

    unsigned = jwt.encode({**claims, "role": "admin"}, None, algorithm="none")
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(unsigned)

    forged = jwt.encode({**claims, "role": "admin"}, "guessed-secret-guessed-secret-123", algorithm="HS256")
    with pytest.raises(jwt.InvalidSignatureError):
        decode_access_token(forged)

    s = get_settings()
    other_aud = jwt.encode({**claims, "aud": "another-service"}, s.jwt_secret.get_secret_value(), algorithm="HS256")
    with pytest.raises(jwt.InvalidAudienceError):
        decode_access_token(other_aud)


def test_jwt_expired_is_rejected():
    s = get_settings()
    _, claims = create_access_token(1, "buyer")
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    expired = jwt.encode({**claims, "iat": past, "nbf": past, "exp": past + timedelta(minutes=15)},
                         s.jwt_secret.get_secret_value(), algorithm="HS256")
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(expired)


async def test_login_error_does_not_reveal_if_account_exists(client, users):
    wrong_pw = await client.post("/auth/login", json={"email": "alice@example.com", "password": "nope-nope-nope"})
    no_user = await client.post("/auth/login", json={"email": "ghost@example.com", "password": "nope-nope-nope"})
    assert wrong_pw.status_code == no_user.status_code == 401
    assert wrong_pw.json() == no_user.json()


async def test_login_is_rate_limited(client, users):
    """T1: credential stuffing against one account."""
    for _ in range(5):
        r = await client.post("/auth/login", json={"email": "alice@example.com", "password": "wrong-password"})
        assert r.status_code == 401
    r = await client.post("/auth/login", json={"email": "alice@example.com", "password": "alice-password-123"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0


async def test_register_hides_hash_and_forbids_role(client):
    r = await client.post("/auth/register", json={"email": "new@example.com", "password": "a-long-password-1"})
    assert r.status_code == 201
    assert "password_hash" not in r.json() and r.json()["role"] == "buyer"
    r = await client.post("/auth/register", json={"email": "evil@example.com", "password": "a-long-password-1", "role": "admin"})
    assert r.status_code == 422


async def test_refresh_rotates_and_reuse_revokes_family(client, users):
    """T6: a replayed refresh token kills the whole session."""
    r = await client.post("/auth/login", json={"email": "alice@example.com", "password": "alice-password-123"})
    first = r.cookies["refresh_token"]
    set_cookie = r.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie and "path=/auth" in set_cookie

    r = await client.post("/auth/refresh", cookies={"refresh_token": first})
    assert r.status_code == 200
    second = r.cookies["refresh_token"]
    assert second != first

    # attacker replays the first (already used) token
    r = await client.post("/auth/refresh", cookies={"refresh_token": first})
    assert r.status_code == 401
    # ...and now the legitimate user's newer token is dead too
    r = await client.post("/auth/refresh", cookies={"refresh_token": second})
    assert r.status_code == 401


async def test_refresh_rejects_foreign_origin(client, users):
    r = await client.post("/auth/login", json={"email": "alice@example.com", "password": "alice-password-123"})
    token = r.cookies["refresh_token"]
    r = await client.post("/auth/refresh", cookies={"refresh_token": token},
                          headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


async def test_logout_revokes_access_token(client, users):
    headers = await login(client, "alice@example.com", "alice-password-123")
    assert (await client.get("/orders", headers=headers)).status_code == 200
    assert (await client.post("/auth/logout", headers=headers)).status_code == 204
    assert (await client.get("/orders", headers=headers)).status_code == 401
