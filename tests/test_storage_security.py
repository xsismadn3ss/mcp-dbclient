import pytest

from mcp_dbclient import security
from mcp_dbclient.models import DbClientError, DbType, redact
from mcp_dbclient.storage import Storage


def test_crud_and_case_insensitive_alias(storage):
    storage.add("DB Pruebas", DbType.REDIS, "redis://h:6379/0", encrypted=False)
    assert storage.get("db pruebas") is not None
    assert storage.get("  db PRUEBAS ") is not None
    with pytest.raises(ValueError):
        storage.add("db pruebas", DbType.POSTGRES, "x", encrypted=False)
    storage.update_last_test("DB Pruebas", True)
    assert storage.get("db pruebas").last_test_ok is True
    removed = storage.remove("db PRUEBAS")
    assert removed is not None and removed.alias == "DB Pruebas"
    assert storage.get("db pruebas") is None


def test_encryption_roundtrip_env(data_home):
    enc, encrypted = security.encrypt("redis://user:secret@host:6379/0")
    assert encrypted and "secret" not in enc
    assert security.decrypt(enc, True) == "redis://user:secret@host:6379/0"


def test_degraded_mode_without_keyring_or_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DBCLIENT_HOME", str(tmp_path))
    monkeypatch.delenv("DBCLIENT_MASTER_KEY", raising=False)
    monkeypatch.setattr(security, "_keyring_get", lambda: (_ for _ in ()).throw(RuntimeError("no backend")))
    security.master_key.cache_clear()
    try:
        assert security.is_degraded()
        enc, encrypted = security.encrypt("texto-plano")
        assert encrypted is False and enc == "texto-plano"
        assert security.decrypt(enc, False) == "texto-plano"
    finally:
        security.master_key.cache_clear()


def test_keyring_fake(tmp_path, monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setenv("DBCLIENT_HOME", str(tmp_path))
    monkeypatch.delenv("DBCLIENT_MASTER_KEY", raising=False)
    monkeypatch.setattr(security, "_keyring_get", lambda: store.get("k"))
    monkeypatch.setattr(security, "_keyring_set", lambda v: store.__setitem__("k", v))
    security.master_key.cache_clear()
    try:
        assert security.key_mode() == "keyring"
        enc, encrypted = security.encrypt("mongodb://u:p@h/db")
        assert encrypted
        assert security.decrypt(enc, True) == "mongodb://u:p@h/db"
        assert "k" in store  # the key lives in the "keyring", not next to the DB
    finally:
        security.master_key.cache_clear()


def test_decrypt_without_key_raises_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("DBCLIENT_HOME", str(tmp_path))
    monkeypatch.delenv("DBCLIENT_MASTER_KEY", raising=False)
    monkeypatch.setattr(security, "_keyring_get", lambda: (_ for _ in ()).throw(RuntimeError("no")))
    security.master_key.cache_clear()
    try:
        with pytest.raises(DbClientError):
            security.decrypt("cualquier-cosa", True)
    finally:
        security.master_key.cache_clear()


def test_redact():
    secret = "postgresql+psycopg://user:p4ss@host/db"
    out = redact(f"failed connecting to {secret} password=abc123", secret)
    assert "p4ss" not in out and "abc123" not in out
    out2 = redact("redis://user:p4ss@host:6379/0")
    assert "p4ss" not in out2


def test_storage_uses_env_home(data_home):
    from mcp_dbclient import config

    assert str(data_home) in str(config.db_path())
