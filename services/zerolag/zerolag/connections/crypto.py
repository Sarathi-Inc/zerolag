"""Fernet encryption for custom-connection secrets, keyed by ZEROLAG_SECRET_KEY."""

from cryptography.fernet import Fernet, InvalidToken

from zerolag.config import Settings


def _fernet() -> Fernet:
    key = Settings().zerolag_secret_key.get_secret_value()
    if not key:
        raise ConnectionError("Custom connections need ZEROLAG_SECRET_KEY set.")
    try:
        return Fernet(key.encode())
    except ValueError as exc:
        raise ConnectionError("Custom connections need ZEROLAG_SECRET_KEY set.") from exc


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ConnectionError("That saved secret can't be read; reconnect the app.") from exc
