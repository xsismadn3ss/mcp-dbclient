"""Cifrado en reposo de las connection strings.

Cadena de resolución de la llave maestra:
1. OS keyring (Credential Manager en Windows / Secret Service en Linux).
2. Variable de entorno DBCLIENT_MASTER_KEY (clave Fernet válida).
3. Modo degradado: texto plano, SOLO con advertencia explícita al usuario.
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
    """(clave Fernet o None, modo). Se cachea por proceso."""
    env_key = os.environ.get(ENV_KEY)
    if env_key:
        try:
            key = env_key.encode()
            Fernet(key)  # valida formato
            return key, MODE_ENV
        except Exception:
            pass  # env inválida: seguimos la cadena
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
    """Devuelve (texto_a_guardar, cifrado?)."""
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
            "La conexión está cifrada pero no hay llave maestra disponible "
            "(keyring no accesible y DBCLIENT_MASTER_KEY no definida). "
            "Vuelve a dar de alta la conexión con `dbclient add`.",
            kind="auth",
        )
    try:
        return Fernet(key).decrypt(stored.encode()).decode()
    except InvalidToken as exc:
        raise DbClientError(
            "No se pudo descifrar la conexión: la llave maestra no corresponde "
            "(¿se restauró la DB desde otra máquina?). Vuelve a darla de alta con `dbclient add`.",
            kind="auth",
        ) from exc
