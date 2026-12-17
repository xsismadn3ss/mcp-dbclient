"""At-rest encryption of connection strings.

Master-key resolution chain:
1. OS keyring (Credential Manager on Windows / Secret Service on Linux).
2. DBCLIENT_MASTER_KEY environment variable (valid Fernet key).
3. Degraded mode: plaintext, ONLY with an explicit warning to the user.
"""

from __future__ import annotations

import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from .models import DbClientError

SERVICE = "mcp-dbclient"
_KEY_USERNAME = "master-key"
ENV_KEY = "DBCLIENT_MASTER_KEY"

MODE_KEYRING = "keyring"
MODE_ENV = "env"
MODE_PLAIN = "plain"


def _keyring_get() -> str | None:
    import keyring

    return keyring.get_password(SERVICE, _KEY_USERNAME)


def _keyring_set(value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, _KEY_USERNAME, value)


@lru_cache(maxsize=1)
def master_key() -> tuple[bytes | None, str]:
    """(Fernet key or None, mode). Cached per process."""
    env_key = os.environ.get(ENV_KEY)
    if env_key:
        try:
            key = env_key.encode()
            Fernet(key)  # valida formato
            return key, MODE_ENV
        except Exception:
            pass  # invalid env key: continue down the chain
    try:
        stored = _keyring_get()
        if stored:
            key = stored.encode()
            Fernet(key)
            return key, MODE_KEYRING
        generated = Fernet.generate_key().decode()
        _keyring_set(generated)
        return generated.encode(), MODE_KEYRING
    except Exception:
        return None, MODE_PLAIN


def key_mode() -> str:
    return master_key()[1]


def is_degraded() -> bool:
    return master_key()[0] is None


def encrypt(plaintext: str) -> tuple[str, bool]:
    """Return (text_to_store, encrypted?)."""
    key, _ = master_key()
    if key is None:
        return plaintext, False
    return Fernet(key).encrypt(plaintext.encode()).decode(), True


def decrypt(stored: str, encrypted: bool) -> str:
    if not encrypted:
        return stored
    key, _mode = master_key()
    if key is None:
        raise DbClientError(
            "The connection is encrypted but no master key is available "
            "(keyring unreachable and DBCLIENT_MASTER_KEY not set). "
            "Re-create the connection with `dbclient add`.",
            kind="auth",
        )
    try:
        return Fernet(key).decrypt(stored.encode()).decode()
    except InvalidToken as exc:
        raise DbClientError(
            "Could not decrypt the connection: the master key does not match "
            "(was the DB restored from another machine?). Re-create it with `dbclient add`.",
            kind="auth",
        ) from exc
