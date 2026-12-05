import time

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.security import oidc
from app.advanced.keys import KeyRing, SigningKey, verify_with_jwks

ISS, AUD = "https://auth.marketplace.example/", "orders-service"


def claims(**extra):
    now = int(time.time())
    return {"sub": "42", "iss": ISS, "aud": AUD, "iat": now, "exp": now + 900, **extra}


def test_rotation_lifecycle():
    key_a, key_b = SigningKey.generate("2026-11-a"), SigningKey.generate("2026-12-b")

    ring = KeyRing(active=key_a)
    token_a = ring.sign(claims())
    assert verify_with_jwks(token_a, ring.jwks(), audience=AUD, issuer=ISS)["sub"] == "42"

    ring = KeyRing(active=key_a, upcoming=[key_b])         # phase 1: publish B
    assert len(ring.jwks()["keys"]) == 2
    ring = KeyRing(active=key_b, previous=[key_a])         # phase 2: sign with B
    token_b = ring.sign(claims())
    assert jwt.get_unverified_header(token_b)["kid"] == "2026-12-b"
    assert verify_with_jwks(token_a, ring.jwks(), audience=AUD, issuer=ISS)   # old token still OK
    ring = KeyRing(active=key_b)                           # phase 3: retire A
    with pytest.raises(jwt.InvalidTokenError, match="unknown signing key"):
        verify_with_jwks(token_a, ring.jwks(), audience=AUD, issuer=ISS)
    assert verify_with_jwks(token_b, ring.jwks(), audience=AUD, issuer=ISS)


def test_jwks_contains_no_private_material():
    jwk = SigningKey.generate("k1").public_jwk()
    assert set(jwk) == {"kty", "crv", "x", "kid", "use", "alg"}        # "d" would be the private key


def test_algorithm_confusion_is_rejected():
    ring = KeyRing(active=SigningKey.generate("k1"))
    forged = jwt.encode(claims(), "attacker-chosen-secret-attacker-chosen", algorithm="HS256",
                        headers={"kid": "k1"})
    with pytest.raises(jwt.InvalidAlgorithmError):
        verify_with_jwks(forged, ring.jwks(), audience=AUD, issuer=ISS)


def test_pem_round_trip():
    from cryptography.hazmat.primitives import serialization
    k = SigningKey.generate("k1")
    pem = k.private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())
    again = SigningKey.from_pem("k1", pem)
    token = KeyRing(active=again).sign(claims())
    assert verify_with_jwks(token, KeyRing(active=k).jwks(), audience=AUD, issuer=ISS)


@pytest.fixture
def idp(monkeypatch):
    ring = KeyRing(active=SigningKey.generate("idp-1"))
    from app import config
    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example.com/")
    monkeypatch.setenv("OIDC_AUDIENCE", "marketplace-api")
    monkeypatch.setenv("OIDC_JWKS_URI", "https://idp.example.com/jwks")
    monkeypatch.setenv("OIDC_ALGORITHMS", '["EdDSA"]')       # the test IdP signs with Ed25519
    config.get_settings.cache_clear()
    oidc.jwks_client.cache_clear()
    monkeypatch.setattr(oidc.jwks_client(), "fetch_data", lambda: ring.jwks())

    def token(**extra):
        now = int(time.time())
        base = {"sub": "kc-7f1e", "iss": "https://idp.example.com/", "aud": "marketplace-api",
                "iat": now, "exp": now + 300}
        return ring.sign({**base, **extra})

    yield token
    config.get_settings.cache_clear()
    oidc.jwks_client.cache_clear()


def test_scopes_from_keycloak_and_entra_shaped_tokens(idp):
    app = FastAPI()

    @app.get("/orders")
    async def orders(claims: oidc.ReadOrders):
        return {"user": claims["sub"]}

    c = TestClient(app)
    keycloak = idp(scope="openid orders:read profile")                 # space-separated "scope"
    entra_user = idp(scp="orders:read")                                # Entra delegated: "scp"
    entra_app = idp(roles=["orders:read"])                             # Entra app-only: "roles"
    for token in (keycloak, entra_user, entra_app):
        assert c.get("/orders", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    no_scope = c.get("/orders", headers={"Authorization": f"Bearer {idp(scope='profile')}"})
    assert no_scope.status_code == 403 and "insufficient_scope" in no_scope.headers["www-authenticate"]
    wrong_aud = c.get("/orders", headers={"Authorization": f"Bearer {idp(aud='other-api', scope='orders:read')}"})
    assert wrong_aud.status_code == 401
    assert c.get("/orders").status_code == 401


async def test_marketplace_in_oidc_mode_links_by_iss_and_sub(client, users, idp, monkeypatch):
    from app import config
    from app.db import SessionLocal
    from app.models import User
    from sqlalchemy import select

    monkeypatch.setenv("AUTH_MODE", "oidc")
    config.get_settings.cache_clear()

    # Same email as alice's local account, different IdP subject: must NOT become alice
    token = idp(sub="kc-mallory", email="alice@example.com")
    for _ in range(2):                                                  # second call reuses the row
        r = await client.get("/orders", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200 and r.json() == []                 # alice's orders stay hidden
    async with SessionLocal() as s:
        linked = (await s.scalars(select(User).where(User.idp_subject == "kc-mallory"))).all()
    assert len(linked) == 1 and linked[0].email is None and linked[0].password_hash is None

    from app.security.tokens import create_access_token
    login = await client.post("/auth/login", json={"email": "alice@example.com",
                                                   "password": "alice-password-123"})
    assert login.status_code == 404                                     # local login is switched off
    self_issued = create_access_token(users["alice"].id, "buyer")[0]
    r = await client.get("/orders", headers={"Authorization": f"Bearer {self_issued}"})
    assert r.status_code == 401                                         # only IdP tokens count now
