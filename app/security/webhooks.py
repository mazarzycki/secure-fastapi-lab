import hashlib
import hmac
import time


def verify_webhook(body: bytes, timestamp: str, signature: str, secret: bytes,
                   tolerance_seconds: int = 300) -> bool:
    """Check an HMAC-SHA256 signature over 'timestamp.body'.

    The timestamp check stops an attacker replaying an old, validly signed event.
    """
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > tolerance_seconds:
        return False
    expected = hmac.new(secret, f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)   # constant-time comparison
