import os
import tempfile

import pytest
from cryptography.fernet import Fernet


@pytest.fixture(autouse=True)
def _clear_key_cache():
    from mcp_dbclient import security

    security.master_key.cache_clear()
    yield
    security.master_key.cache_clear()


@pytest.fixture()
def data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DBCLIENT_HOME", str(tmp_path))
    monkeypatch.setenv("DBCLIENT_MASTER_KEY", Fernet.generate_key().decode())
    return tmp_path


@pytest.fixture()
def storage(data_home):
    from mcp_dbclient.storage import Storage

    return Storage()
