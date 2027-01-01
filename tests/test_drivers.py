import asyncio

import pytest

from mcp_dbclient.drivers.base import test_with_retry as retry_with_backoff
from mcp_dbclient.drivers.mongodb import parse_query
from mcp_dbclient.drivers.redis import parse_command
from mcp_dbclient.drivers.relational import (
    _execute_sync,
    build_url,
    parse_extra_params,
    validate_single_statement,
)
from mcp_dbclient.models import DbClientError, DbType, normalize
from mcp_dbclient.models import TestResult as TResult


def test_build_url_encodes_special_password():
    url = build_url(DbType.POSTGRES, "localhost", 5432, "user", "p@ss:w/rd#1", "mi_db")
    from sqlalchemy.engine import URL

    assert url.password == "p@ss:w/rd#1"
    assert url.drivername == "postgresql+psycopg"
    assert "***" not in url.render_as_string(hide_password=False)
    # the roundtrip parses the password as-is
    parsed = URL.create("postgresql+psycopg", "user", "p@ss:w/rd#1", "localhost", 5432, "mi_db")
    assert parsed.password == "p@ss:w/rd#1"


def test_parse_extra_params():
    assert parse_extra_params("") == {}
    assert parse_extra_params("sslmode=require; timeout=30") == {"sslmode": "require", "timeout": "30"}
    with pytest.raises(DbClientError):
        parse_extra_params("sin-valor")


def test_single_statement():
    assert validate_single_statement("SELECT 1;") == "SELECT 1"
    assert validate_single_statement("SELECT 1") == "SELECT 1"
    with pytest.raises(DbClientError):
        validate_single_statement("SELECT 1; DELETE FROM t")


def test_execute_sqlite_real(tmp_path):
    dsn = f"sqlite:///{tmp_path / 'test.db'}"
    r = _execute_sync(dsn, "CREATE TABLE t (id INTEGER, name TEXT)", 10)
    assert r.rowcount == 0
    r = _execute_sync(dsn, "INSERT INTO t VALUES (1, 'a'), (2, 'b'), (3, 'c')", 10)
    assert r.rowcount == 3
    r = _execute_sync(dsn, "SELECT * FROM t ORDER BY id", 2)
    assert r.truncated is True
    assert r.rows == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    assert r.columns == ["id", "name"]


def test_normalize():
    assert normalize(("a", 1)) == ["a", 1]
    import datetime
    from decimal import Decimal
    import uuid

    assert normalize(datetime.date(2026, 1, 2)) == "2026-01-02"
    assert normalize(Decimal("1.5")) == 1.5
    assert normalize(uuid.UUID(int=0)) == "00000000-0000-0000-0000-000000000000"
    assert normalize(b"hola") == "hola"


def test_mongo_parse():
    spec = parse_query('{"collection":"users","operation":"find","filter":{"a":1}}')
    assert spec["operation"] == "find"
    with pytest.raises(DbClientError):
        parse_query('{"collection":"users","operation":"drop"}')
    with pytest.raises(DbClientError):
        parse_query("no-es-json")
    with pytest.raises(DbClientError):
        parse_query('{"operation":"find"}')


def test_mongo_auth_hint():
    from pymongo.errors import OperationFailure

    from mcp_dbclient.drivers.mongodb import _auth_hint_message

    msg = _auth_hint_message(OperationFailure("Authentication failed.", 18), "dsn")
    assert "authSource=admin" in msg
    other = _auth_hint_message(OperationFailure("some other error", 123), "dsn")
    assert "authSource" not in other


class _FakeMongoCursor:
    def __init__(self, docs):
        self._docs = docs
        self._limit = None

    def limit(self, n):
        self._limit = n
        return self

    def sort(self, spec):
        return self

    def __aiter__(self):
        docs = self._docs[: self._limit] if self._limit is not None else self._docs

        async def gen():
            for doc in docs:
                yield doc

        return gen()


def _fake_mongo_client(monkeypatch, docs):
    from mcp_dbclient.drivers import mongodb

    class Coll:
        def find(self, filter_, projection=None):
            return _FakeMongoCursor(docs)

    class DB:
        def __getitem__(self, name):
            return Coll()

    class Client:
        def get_default_database(self):
            return DB()

        async def close(self):
            pass

    monkeypatch.setattr(mongodb, "_client", lambda dsn: Client())
    return mongodb.MongoDriver()


def test_mongo_find_respects_limit(monkeypatch):
    driver = _fake_mongo_client(monkeypatch, [{"_id": i} for i in range(10)])
    query = '{"collection":"users","operation":"find","filter":{},"limit":2}'
    result = asyncio.run(driver.execute_query("mongodb://h/db", query, max_rows=100))
    assert result.rows == [{"_id": 0}, {"_id": 1}]
    assert result.truncated is True


def test_mongo_find_respects_max_rows_over_limit(monkeypatch):
    driver = _fake_mongo_client(monkeypatch, [{"_id": i} for i in range(10)])
    query = '{"collection":"users","operation":"find","filter":{},"limit":50}'
    result = asyncio.run(driver.execute_query("mongodb://h/db", query, max_rows=3))
    assert result.rows == [{"_id": 0}, {"_id": 1}, {"_id": 2}]
    assert result.truncated is True


def test_mongo_find_not_truncated_when_all_fit(monkeypatch):
    driver = _fake_mongo_client(monkeypatch, [{"_id": 0}, {"_id": 1}])
    query = '{"collection":"users","operation":"find","filter":{},"limit":2}'
    result = asyncio.run(driver.execute_query("mongodb://h/db", query, max_rows=100))
    assert result.rows == [{"_id": 0}, {"_id": 1}]
    assert result.truncated is False


def test_mongo_find_rejects_invalid_limit(monkeypatch):
    driver = _fake_mongo_client(monkeypatch, [{"_id": 0}])
    for bad in ('"abc"', "-1"):
        query = '{"collection":"users","operation":"find","filter":{},"limit":%s}' % bad
        with pytest.raises(DbClientError) as excinfo:
            asyncio.run(driver.execute_query("mongodb://h/db", query, max_rows=100))
        assert excinfo.value.kind == "validation"


def test_redis_parse():
    assert parse_command("SET k 'a b'") == ["SET", "k", "a b"]
    with pytest.raises(DbClientError):
        parse_command("   ")


def test_ado_net_sqlserver():
    from mcp_dbclient.drivers.relational import build_url_from_ado_net

    url = build_url_from_ado_net(
        "Server=db.local,1433;Database=MiBase-Test;User Id=sa;Password=FakePass123!;TrustServerCertificate=True;"
    )
    assert url.host == "db.local" and url.port == 1433
    assert url.database == "MiBase-Test" and url.username == "sa"
    assert url.password == "FakePass123!"
    assert url.query["TrustServerCertificate"] == "yes"  # ADO.NET True -> ODBC yes

    # quoted password with ';' inside + alternate aliases
    url2 = build_url_from_ado_net('Data Source=h;Initial Catalog=db;UID=u;PWD="p;ss";Encrypt=True')
    assert url2.password == "p;ss" and url2.query["Encrypt"] == "yes"

    # SSPI needs no user/password
    url3 = build_url_from_ado_net("Server=h;Database=db;Integrated Security=SSPI;")
    assert url3.query["Trusted_Connection"] == "yes" and not url3.username

    with pytest.raises(DbClientError):
        build_url_from_ado_net("Server=h;Database=db;")  # faltan credenciales
    with pytest.raises(DbClientError):
        build_url_from_ado_net("Server=h\\INSTANCIA;Database=db;User Id=u;Password=p;")


def test_odbc_bool_normalized_in_build_url():
    url = build_url(DbType.SQLSERVER, "h", 1433, "u", "p", "db",
                    {"TrustServerCertificate": "True", "Encrypt": "false"})
    assert url.query["TrustServerCertificate"] == "yes"
    assert url.query["Encrypt"] == "no"


class _FakeDriver:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    async def test_connection(self, dsn):
        self.calls += 1
        return self.results.pop(0)


def test_retry_only_on_network():
    net = TResult(ok=False, error="timeout", error_kind="network")
    ok = TResult(ok=True)
    driver = _FakeDriver([net, net, ok])
    result = asyncio.run(retry_with_backoff(driver, "dsn", attempts=4, base_delay=0.01))
    assert result.ok and driver.calls == 3

    auth = TResult(ok=False, error="denied", error_kind="auth")
    driver2 = _FakeDriver([auth, ok])
    result2 = asyncio.run(retry_with_backoff(driver2, "dsn", attempts=4, base_delay=0.01))
    assert not result2.ok and driver2.calls == 1
