import hashlib
import hmac
import os

from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.types import String, TypeDecorator


class FieldCipher:
    """Encrypts single values. Keys are listed newest first; any of them can decrypt."""

    def __init__(self, keys: list[str]):
        self._mf = MultiFernet([Fernet(k) for k in keys])

    def encrypt(self, plaintext: str) -> str:
        return self._mf.encrypt(plaintext.encode()).decode()      # always uses the newest key

    def decrypt(self, token: str) -> str:
        return self._mf.decrypt(token.encode()).decode()          # tries each key in turn

    def rotate(self, token: str) -> str:
        return self._mf.rotate(token.encode()).decode()           # re-encrypt with the newest key


class EncryptedString(TypeDecorator):
    """A column type: Python sees plain text, the database only ever sees ciphertext."""
    impl = String
    cache_ok = True

    def __init__(self, cipher: FieldCipher, length: int = 512):
        super().__init__(length)
        self.cipher = cipher

    def process_bind_param(self, value, dialect):      # Python -> database
        return None if value is None else self.cipher.encrypt(value)

    def process_result_value(self, value, dialect):    # database -> Python
        return None if value is None else self.cipher.decrypt(value)


def blind_index(value: str, key: bytes) -> str:
    """A searchable fingerprint of an encrypted value (use a key separate from the encryption key)."""
    return hmac.new(key, value.strip().lower().encode(), hashlib.sha256).hexdigest()


# ---------- envelope encryption: a fresh data key per record, wrapped by a master key ----------

def envelope_encrypt(plaintext: bytes, wrap_key, context: bytes) -> dict:
    data_key = AESGCM.generate_key(bit_length=256)    # used once, for this record only
    nonce = os.urandom(12)                            # never reuse a nonce with the same key
    # context (e.g. b"user:42:iban") is "associated data": authenticated but not secret.
    # A ciphertext copied into another row or column fails to decrypt.
    ciphertext = AESGCM(data_key).encrypt(nonce, plaintext, context)
    return {"wrapped_key": wrap_key(data_key), "nonce": nonce, "ciphertext": ciphertext}


def envelope_decrypt(record: dict, unwrap_key, context: bytes) -> bytes:
    data_key = unwrap_key(record["wrapped_key"])      # in production: a call to your KMS
    return AESGCM(data_key).decrypt(record["nonce"], record["ciphertext"], context)
