"""Encrypt stored myTonies passwords at rest when TONIEFI_SECRET_KEY is set.

With no key (a home install) values pass through unchanged, so an existing
database keeps working. With a key every stored value is sealed, and one that
cannot be opened (plaintext, garbage, another key) reads as None: the caller
treats that as "no saved credentials", never as a crash.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from . import config

PREFIX = "enc:v1:"


def seal(text: str) -> str:
    if not config.SECRET_KEY:
        return text
    return PREFIX + Fernet(config.SECRET_KEY).encrypt(text.encode()).decode()


def unseal(stored: str) -> str | None:
    if not config.SECRET_KEY:
        return stored
    if not stored.startswith(PREFIX):
        return None
    try:
        return Fernet(config.SECRET_KEY).decrypt(stored[len(PREFIX):].encode()).decode()
    except (InvalidToken, UnicodeDecodeError):
        return None
