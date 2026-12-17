import asyncio

import pytest
from typer.testing import CliRunner

from mcp_dbclient import cli, mcp_server
from mcp_dbclient.models import DbType
from mcp_dbclient.models import TestResult as TResult
from mcp_dbclient.storage import get_storage

runner = CliRunner()


async def _fake_test_ok(dsn):
    return TResult(ok=True, latency_ms=1.0)


def test_cli_add_list_remove_redis(data_home, monkeypatch):
    monkeypatch.setattr(cli, "test_with_retry", lambda driver, dsn, **kw: asyncio.sleep(0, result=TResult(ok=True, latency_ms=1.0)))

    result = runner.invoke(cli.app, ["add"], input="redis\ndb pruebas\nredis://user:secret@host:6379/0\n")
    assert result.exit_code == 0, result.output
    assert "Conexión OK" in result.output
    assert "secret" not in result.output  # la DSN oculta no se ecoa

    # lo guardado está cifrado y sin el secreto en claro
    stored = get_storage().get("db pruebas")
    assert stored is not None and stored.encrypted and "secret" not in stored.conn_enc
    assert stored.last_test_ok is True

    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    assert "db pruebas" in result.output and "Redis" in result.output

    result = runner.invoke(cli.app, ["remove", "db pruebas"], input="y\n")
    assert result.exit_code == 0, result.output
    assert get_storage().get("db pruebas") is None


def test_cli_help_muestra_figlet_antes_del_indice():
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    # fragmento distintivo del figlet de "dbclient" (fuente standard de pyfiglet)
    assert "__| | |__" in result.output
    assert result.output.index("__| | |__") < result.output.index("Commands")
    assert "list" in result.output and "mcp" in result.output


def test_banner_figlet_es_verde():
    import io

    buf = io.StringIO()
    cli._print_banner(file=buf)
    output = buf.getvalue()
    assert "__| | |__" in output
    # colorama: \x1b[1m = Style.BRIGHT, \x1b[92m = Fore.LIGHTGREEN_EX, \x1b[32m = Fore.GREEN
    assert "\x1b[1m\x1b[92m" in output or "\x1b[1m\x1b[32m" in output
    assert "\x1b[0m" in output  # Style.RESET_ALL al final de cada línea


def test_cli_sin_argumentos_muestra_figlet():
    result = runner.invoke(cli.app, [])
    assert result.exit_code == 0, result.output
    assert "__| | |__" in result.output


def test_cli_add_sqlserver_pegando_cadena_ado(data_home, monkeypatch):
    from mcp_dbclient import security as sec

    seen: dict[str, str] = {}

    async def fake_retry(driver, dsn, **kw):
        seen["dsn"] = dsn
        return TResult(ok=True, latency_ms=1.0)

    monkeypatch.setattr(cli, "test_with_retry", fake_retry)
    monkeypatch.setattr(cli, "recommend_sqlserver_driver", lambda: "ODBC Driver 18 for SQL Server")

    cadena = ("Server=localhost,1433;Database=MiBase-Test;User Id=sa;"
              "Password=FakePass123!;TrustServerCertificate=True;")
    result = runner.invoke(cli.app, ["add"], input=f"sqlserver\naure sqlserver local\ny\n{cadena}\n")
    assert result.exit_code == 0, result.output
    assert "FakePass123" not in result.output
    # la URL interna trae el booleano ya normalizado para ODBC
    assert "TrustServerCertificate=yes" in seen["dsn"]
    assert "TrustServerCertificate=True" not in seen["dsn"]

    stored = get_storage().get("aure sqlserver local")
    assert stored is not None and stored.type is DbType.SQLSERVER
    plain = sec.decrypt(stored.conn_enc, stored.encrypted)
    assert "MiBase-Test" in plain and "localhost" in plain


def test_cli_add_rechaza_alias_duplicado(data_home, monkeypatch):
    get_storage().add("x", DbType.REDIS, "enc", encrypted=False)
    result = runner.invoke(cli.app, ["add"], input="redis\nx\n")
    assert result.exit_code != 0
    assert "Ya existe" in result.output


def test_mcp_list_check_true(data_home, monkeypatch):
    from mcp_dbclient import security as sec

    enc, encrypted = sec.encrypt("redis://user:secret@host:6379/0")
    get_storage().add("cache check", DbType.REDIS, enc, encrypted=encrypted)

    class FakeDriver:
        async def test_connection(self, dsn):
            assert dsn == "redis://user:secret@host:6379/0"
            return TResult(ok=True, latency_ms=3.0)

    monkeypatch.setattr(mcp_server, "get_driver", lambda t: FakeDriver())
    out = asyncio.run(mcp_server._list_tool(check=True))
    item = out["connections"][0]
    assert item["status"] == "ok" and item["latency_ms"] == 3.0
    assert "secret" not in str(out)
    assert get_storage().get("cache check").last_test_ok is True


def test_mcp_list_y_opciones(data_home):
    get_storage().add("db beta", DbType.POSTGRES, "enc", encrypted=False)
    out = asyncio.run(mcp_server._list_tool())
    assert out["ok"] and out["connections"][0]["alias"] == "db beta"
    assert out["connections"][0]["type"] == "postgres"
    assert "enc" not in str(out)

    opts = mcp_server._query_options_tool()
    types = [o["type"] for o in opts["options"]]
    assert "postgres|mysql|sqlserver" in types and "mongodb" in types and "redis" in types


def test_mcp_alias_inexistente(data_home):
    out = asyncio.run(mcp_server._query_tool("nope", "SELECT 1"))
    assert out["ok"] is False and out["error_kind"] == "validation"
    out = asyncio.run(mcp_server._test_conn_tool("nope"))
    assert out["ok"] is False


def test_mcp_test_conn_actualiza_estado(data_home, monkeypatch):
    from mcp_dbclient import security as sec

    enc, encrypted = sec.encrypt("redis://user:secret@host:6379/0")
    conn = get_storage().add("cache1", DbType.REDIS, enc, encrypted=encrypted)

    class FakeDriver:
        async def test_connection(self, dsn):
            assert dsn == "redis://user:secret@host:6379/0"  # descifrada solo aquí
            return TResult(ok=True, latency_ms=2.0)

    monkeypatch.setattr(mcp_server, "get_driver", lambda t: FakeDriver())
    out = asyncio.run(mcp_server._test_conn_tool("cache1"))
    assert out["ok"] is True and out["alias"] == "cache1"
    assert "secret" not in str(out)
    assert get_storage().get("cache1").last_test_ok is True
