import hashlib
import hmac
import time

import pytest

from app.security.ssrf import UnsafeURLError, resolve_public_url
from app.security.webhooks import verify_webhook


@pytest.mark.parametrize("url", [
    "http://example.com/a.png",                 # not https
    "https://127.0.0.1/a.png",                  # loopback
    "https://169.254.169.254/latest/meta-data", # cloud metadata service
    "https://10.0.0.5/a.png",                   # private network
    "https://[::1]/a.png",                      # IPv6 loopback
    "https://user:pw@example.com/a.png",        # credentials in URL
    "https://example.com:6379/",                # odd port
])
async def test_ssrf_guard_blocks(url):
    with pytest.raises(UnsafeURLError):
        await resolve_public_url(url)


def test_webhook_signature():
    """T7: forged webhook."""
    secret, body = b"whsec_test", b'{"event":"payment.succeeded","order":42}'
    ts = str(int(time.time()))
    good = hmac.new(secret, f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert verify_webhook(body, ts, good, secret)
    assert not verify_webhook(body.replace(b"42", b"43"), ts, good, secret)
    old = str(int(time.time()) - 3600)
    old_sig = hmac.new(secret, f"{old}.".encode() + body, hashlib.sha256).hexdigest()
    assert not verify_webhook(body, old, old_sig, secret)       # replay of an old event
