import os

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Column, Integer, String, create_engine, select, text
from sqlalchemy.orm import DeclarativeBase, Session

from app.advanced.field_crypto import (EncryptedString, FieldCipher, blind_index,
                                       envelope_decrypt, envelope_encrypt)

OLD_KEY, NEW_KEY = Fernet.generate_key().decode(), Fernet.generate_key().decode()
INDEX_KEY = os.urandom(32)
cipher = FieldCipher([OLD_KEY])


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customer"
    id = Column(Integer, primary_key=True)
    phone = Column(EncryptedString(cipher))
    email_enc = Column(EncryptedString(cipher))
    email_bidx = Column(String(64), index=True)        # blind index for lookups


def test_encrypted_column_round_trip_and_lookup():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Customer(phone="+34 600 111 222", email_enc="Ana@Example.com",
                       email_bidx=blind_index("Ana@Example.com", INDEX_KEY)))
        s.commit()
        raw = s.execute(text("SELECT phone FROM customer")).scalar()
        assert raw.startswith("gAAAAA") and "600" not in raw            # the database sees ciphertext
        found = s.scalars(select(Customer).where(
            Customer.email_bidx == blind_index("  ana@example.com", INDEX_KEY))).one()
        assert found.phone == "+34 600 111 222"                          # the app sees plain text


def test_key_rotation():
    old_token = FieldCipher([OLD_KEY]).encrypt("secret")
    both = FieldCipher([NEW_KEY, OLD_KEY])
    assert both.decrypt(old_token) == "secret"                           # old data still readable
    rotated = both.rotate(old_token)
    assert FieldCipher([NEW_KEY]).decrypt(rotated) == "secret"           # old key can now be dropped
    with pytest.raises(InvalidToken):
        FieldCipher([NEW_KEY]).decrypt(old_token)


def test_envelope_encryption_binds_context():
    master = AESGCM(AESGCM.generate_key(bit_length=256))                 # stand-in for a KMS key
    wrap = lambda dk: (n := os.urandom(12)) + master.encrypt(n, dk, b"wrap")
    unwrap = lambda blob: master.decrypt(blob[:12], blob[12:], b"wrap")

    record = envelope_encrypt(b"ES91 2100 0418 4502 0005 1332", wrap, b"user:42:iban")
    assert envelope_decrypt(record, unwrap, b"user:42:iban") == b"ES91 2100 0418 4502 0005 1332"
    with pytest.raises(InvalidTag):
        envelope_decrypt(record, unwrap, b"user:43:iban")               # copied to another user's row
