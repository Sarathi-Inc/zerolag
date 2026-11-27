from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()


def hash_password(plain: str) -> str:
    return _hasher.hash(plain)


def verify_password(hash: str, plain: str) -> bool:
    try:
        return _hasher.verify(hash, plain)
    except (VerificationError, InvalidHashError):
        return False
