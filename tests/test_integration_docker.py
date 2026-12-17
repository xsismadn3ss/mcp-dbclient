"""Integración real contra docker-compose.yml. Opt-in:

    docker compose up -d
    $env:DBCLIENT_DOCKER_TESTS="1"; uv run pytest tests/test_integration_docker.py -q
    docker compose down
"""

import asyncio
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("DBCLIENT_DOCKER_TESTS") != "1",
    reason="Integración Docker desactivada (DBCLIENT_DOCKER_TESTS!=1)",
)


def _seed(storage, security, alias, db_type, dsn):
    enc, encrypted = security.encrypt(str(dsn))
    storage.add(alias, db_type, enc, encrypted=encrypted)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def seeded(data_home):
    from mcp_dbclient import security
    from mcp_dbclient.drivers.relational import build_url
    from mcp_dbclient.models import DbType
    from mcp_dbclient.storage import get_storage

    st = get_storage()
    _seed(st, security, "pg it", DbType.POSTGRES,
          build_url(DbType.POSTGRES, "127.0.0.1", 15432, "testuser", "testpass", "testdb").render_as_string(hide_password=False))
    _seed(st, security, "mysql it", DbType.MYSQL,
          build_url(DbType.MYSQL, "127.0.0.1", 13306, "testuser", "testpass", "testdb").render_as_string(hide_password=False))
    _seed(st, security, "sqlserver it", DbType.SQLSERVER,
          build_url(DbType.SQLSERVER, "127.0.0.1", 11433, "sa", "Testpass1!", "master",
                    {"TrustServerCertificate": "yes"}).render_as_string(hide_password=False))
    _seed(st, security, "redis it", DbType.REDIS, "redis://:testpass@127.0.0.1:16379/0")
    _seed(st, security, "mongo it", DbType.MONGODB,
          "mongodb://testuser:testpass@127.0.0.1:17017/testdb?authSource=admin")

    # espera a que cada contenedor acepte conexiones (arranque en frío)
    import time

    from mcp_dbclient import mcp_server

    for alias in ("pg it", "mysql it", "sqlserver it", "redis it", "mongo it"):
        deadline = time.time() + 180
        while True:
            res = asyncio.run(mcp_server._test_conn_tool(alias))
            if res["ok"]:
                break
            assert time.time() < deadline, f"{alias} nunca estuvo listo: {res}"
            time.sleep(3)
    return st


def _q(alias, text):
    from mcp_dbclient import mcp_server

    result = _run(mcp_server._query_tool(alias, text))
    assert result["ok"], result
    return result


def test_postgres_lectura_escritura(seeded):
    _q("pg it", "CREATE TABLE it_t (id INT, name TEXT)")
    try:
        _q("pg it", "INSERT INTO it_t VALUES (1, 'hola')")
        assert _q("pg it", "SELECT id, name FROM it_t")["rows"] == [{"id": 1, "name": "hola"}]
    finally:
        _q("pg it", "DROP TABLE IF EXISTS it_t")


def test_mysql_lectura_escritura(seeded):
    _q("mysql it", "CREATE TABLE it_t (id INT, name VARCHAR(50))")
    try:
        _q("mysql it", "INSERT INTO it_t VALUES (1, 'hola')")
        assert _q("mysql it", "SELECT id, name FROM it_t")["rows"] == [{"id": 1, "name": "hola"}]
    finally:
        _q("mysql it", "DROP TABLE IF EXISTS it_t")


def test_sqlserver_lectura_escritura(seeded):
    _q("sqlserver it", "CREATE TABLE it_t (id INT, name NVARCHAR(50))")
    try:
        _q("sqlserver it", "INSERT INTO it_t VALUES (1, 'hola')")
        assert _q("sqlserver it", "SELECT id, name FROM it_t")["rows"] == [{"id": 1, "name": "hola"}]
    finally:
        _q("sqlserver it", "DROP TABLE IF EXISTS it_t")


def test_redis_lectura_escritura(seeded):
    _q("redis it", "SET it:key hola")
    assert _q("redis it", "GET it:key")["value"] == "hola"
    _q("redis it", "DEL it:key")


def test_mongo_crud_json(seeded):
    _q("mongo it", '{"collection":"it","operation":"insertOne","document":{"name":"hola"}}')
    rows = _q("mongo it", '{"collection":"it","operation":"find","filter":{"name":"hola"}}')["rows"]
    assert rows and rows[0]["name"] == "hola"
    _q("mongo it", '{"collection":"it","operation":"deleteMany","filter":{}}')
