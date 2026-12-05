import io
import logging
import sys
import time

import jwt
import pytest

from app.advanced.keys import KeyRing, SigningKey
from app.logging_config import JsonFormatter
from app.security.oidc import make_jwks_client
from app.security.tokens import LEEWAY_SECONDS, create_access_token, decode_access_token

DUMMY = "dummy-pass-7Q"            # too short for registration: will be rejected with 422


@pytest.fixture
def captured_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield stream
    root.removeHandler(handler)
    root.setLevel(old_level)


async def test_password_absent_from_422_and_logs(client, users, captured_logs):
    r = await client.post("/auth/register", json={"email": "new@example.com", "password": DUMMY})
    assert r.status_code == 422
    assert DUMMY not in r.text
    assert r.json()["detail"][0]["loc"] == ["body", "password"]     # still useful to the client
    assert "input" not in r.json()["detail"][0]

    r = await client.post("/auth/login", json={"email": "alice@example.com", "password": DUMMY})
    assert r.status_code == 401
    assert DUMMY not in captured_logs.getvalue()
    assert '"action": "login"' in captured_logs.getvalue()          # the audit event was logged


def test_formatter_scrubs_message_and_exception_text():
    record = logging.LogRecord("app", logging.ERROR, __file__, 1,
                               "login failed for a@b.c password=hunter2hunter2", None, None)
    try:
        raise ValueError("upstream rejected Authorization: Bearer abc.def.ghi "
                         "and input_value='hunter2hunter2'")
    except ValueError:
        record.exc_info = sys.exc_info()
    line = JsonFormatter().format(record)
    assert "hunter2hunter2" not in line and "abc.def.ghi" not in line
    assert "a@b.c" in line                                            # ordinary text survives


async def test_deny_list_outlives_the_leeway(client, users, redis):
    """A logged-out token must stay rejected for as long as decode() would accept it."""
    headers = {"Authorization": f"Bearer {create_access_token(1, 'buyer')[0]}"}
    claims = decode_access_token(headers["Authorization"].split()[1])
    assert (await client.post("/auth/logout", headers=headers)).status_code == 204
    ttl = await redis.ttl(f"revoked_jti:{claims['jti']}")
    still_decodable_for = claims["exp"] - time.time() + LEEWAY_SECONDS
    assert ttl >= still_decodable_for


async def test_failed_refresh_deletes_the_cookie(client, users):
    r = await client.post("/auth/refresh", headers={"Cookie": "refresh_token=not-a-real-token"})
    assert r.status_code == 401
    set_cookie = r.headers.get("set-cookie", "").lower()
    assert set_cookie.startswith("refresh_token=") and "max-age=0" in set_cookie
    assert "path=/auth" in set_cookie


def test_removed_signing_key_stops_working_after_jwks_lifespan():
    old, new = SigningKey.generate("old"), SigningKey.generate("new")
    published = {"jwks": KeyRing(active=old).jwks()}
    now = int(time.time())
    token = KeyRing(active=old).sign({"sub": "1", "iat": now, "exp": now + 900})

    def client_with(**kwargs):
        c = make_jwks_client("https://idp.example/jwks", lifespan=1) if not kwargs \
            else jwt.PyJWKClient("https://idp.example/jwks", lifespan=1, **kwargs)
        c.fetch_data = lambda: published["jwks"]
        c.get_signing_key_from_jwt(token)                  # warm the caches
        return c

    ours, trap = client_with(), client_with(cache_keys=True)
    published["jwks"] = KeyRing(active=new).jwks()        # emergency: "old" removed by the IdP
    time.sleep(1.2)                                       # the JWK Set cache has expired

    with pytest.raises(jwt.PyJWKClientError):
        ours.get_signing_key_from_jwt(token)              # removed key: rejected
    assert trap.get_signing_key_from_jwt(token)           # cache_keys=True: STILL trusted
