import hmac
import secrets
import time

import pyotp

from app.security.passwords import password_hash

ISSUER_NAME = "Marketplace"
STEP = 30          # seconds per code (the TOTP standard default)
DRIFT_STEPS = 1    # also accept the previous and next code, for clocks that are slightly off


def new_totp_secret() -> str:
    """160 random bits, base32-encoded. Store it ENCRYPTED (Part 17), never in plain text."""
    return pyotp.random_base32()


def provisioning_uri(secret: str, email: str) -> str:
    """The otpauth:// link that authenticator apps read from a QR code."""
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER_NAME)


async def verify_totp(redis, user_id: int, secret: str, code: str, now: float | None = None) -> bool:
    if not (len(code) == 6 and code.isdigit()):
        return False
    totp = pyotp.TOTP(secret, interval=STEP)
    now = time.time() if now is None else now
    for offset in range(-DRIFT_STEPS, DRIFT_STEPS + 1):
        moment = now + offset * STEP
        if hmac.compare_digest(totp.at(moment), code):
            counter = int(moment // STEP)               # which 30-second window the code belongs to
            # SET NX succeeds only the first time: a code can be used once, even by two
            # requests arriving at the same instant (replay protection)
            first_use = await redis.set(f"totp_used:{user_id}:{counter}", 1,
                                        nx=True, ex=STEP * (2 * DRIFT_STEPS + 2))
            return bool(first_use)
    return False


def new_recovery_codes(count: int = 10) -> tuple[list[str], list[str]]:
    """Return (codes to show the user ONCE, hashes to store)."""
    codes = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(count)]
    return codes, [password_hash.hash(c) for c in codes]


def use_recovery_code(code: str, stored_hashes: list[str]) -> list[str] | None:
    """If the code matches, return the remaining hashes (the code is used up). Else None."""
    candidate = code.strip().lower()
    for i, stored in enumerate(stored_hashes):
        if password_hash.verify(candidate, stored):
            return stored_hashes[:i] + stored_hashes[i + 1:]
    return None


# ---------- the two-step login ----------
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from app.config import get_settings


def create_mfa_pending_token(user_id: int) -> str:
    """Proof that step 1 (password) succeeded. Useless as an access token."""
    s = get_settings()
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user_id), "typ": "mfa_pending", "iss": s.jwt_issuer,
              "aud": s.jwt_audience, "iat": now, "exp": now + timedelta(minutes=5),
              "jti": uuid.uuid4().hex}
    return jwt.encode(claims, s.jwt_secret.get_secret_value(), algorithm=s.jwt_algorithm)


def decode_mfa_pending_token(token: str) -> dict:
    s = get_settings()
    claims = jwt.decode(token, s.jwt_secret.get_secret_value(), algorithms=[s.jwt_algorithm],
                        audience=s.jwt_audience, issuer=s.jwt_issuer)
    if claims.get("typ") != "mfa_pending":
        raise jwt.InvalidTokenError("not an MFA token")
    return claims
