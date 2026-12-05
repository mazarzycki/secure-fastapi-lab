from pwdlib import PasswordHash

# Argon2id with the library's recommended parameters
password_hash = PasswordHash.recommended()

# Used when the user does not exist, so both paths cost one Argon2 verification
DUMMY_HASH = password_hash.hash("not-a-real-password-just-for-timing")


def hash_password(plain: str) -> str:
    return password_hash.hash(plain)


def verify_password(plain: str, hashed: str) -> tuple[bool, str | None]:
    """Return (is_valid, new_hash_or_None).

    new_hash is set when the stored hash uses outdated parameters
    or algorithm; save it so hashes upgrade on the next login.
    """
    return password_hash.verify_and_update(plain, hashed)
