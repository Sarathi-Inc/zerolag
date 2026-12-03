"""Fernet encryption for custom-connection secrets, keyed by ZEROLAG_SECRET_KEY."""

from cryptography.fernet import Fernet, InvalidToken

from zerolag.config import Settings


class ConnectionsError(Exception):
    """A plain sentence that is safe to show."""


def _fernet(settings: Settings | None) -> Fernet:
    key = (settings or Settings()).zerolag_secret_key.get_secret_value()
    if not key:
        raise ConnectionsError("Custom connections need ZEROLAG_SECRET_KEY set.")
    try:
        return Fernet(key.encode())
    except ValueError as exc:
        raise ConnectionsError("Custom connections need ZEROLAG_SECRET_KEY set.") from exc


def encrypt(plain: str, settings: Settings | None = None) -> str:
    return _fernet(settings).encrypt(plain.encode()).decode()


def decrypt(token: str, settings: Settings | None = None) -> str:
    try:
        return _fernet(settings).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ConnectionsError("That saved secret can't be read; reconnect the app.") from exc
