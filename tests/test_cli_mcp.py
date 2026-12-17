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

    result = runner.invoke(cli.app, ["add"], input="redis\ntest db\nredis://user:secret@host:6379/0\n")
    assert result.exit_code == 0, result.output
    assert "Connection OK" in result.output
    assert "secret" not in result.output  # the hidden DSN is not echoed

    # what was saved is encrypted, without the plaintext secret
    stored = get_storage().get("test db")
    assert stored is not None and stored.encrypted and "secret" not in stored.conn_enc
    assert stored.last_test_ok is True

    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    assert "test db" in result.output and "Redis" in result.output

    result = runner.invoke(cli.app, ["remove", "test db"], input="y\n")
    assert result.exit_code == 0, result.output
    assert get_storage().get("test db") is None


def test_cli_help_shows_figlet_before_index():
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    # distinctive fragment of the "dbclient" figlet (pyfiglet standard font)
    assert "__| | |__" in result.output
    assert result.output.index("__| | |__") < result.output.index("Commands")
    assert "list" in result.output and "mcp" in result.output


def test_figlet_banner_is_green():
    import io

    buf = io.StringIO()
    cli._print_banner(file=buf)
    output = buf.getvalue()
    assert "__| | |__" in output
    # colorama: \x1b[1m = Style.BRIGHT, \x1b[92m = Fore.LIGHTGREEN_EX, \x1b[32m = Fore.GREEN
    assert "\x1b[1m\x1b[92m" in output or "\x1b[1m\x1b[32m" in output
    assert "\x1b[0m" in output  # Style.RESET_ALL at the end of each line


def test_cli_no_args_shows_figlet():
    result = runner.invoke(cli.app, [])
    assert result.exit_code == 0, result.output
    assert "__| | |__" in result.output


def test_cli_add_sqlserver_pasting_ado_string(data_home, monkeypatch):
    from mcp_dbclient import security as sec

    seen: dict[str, str] = {}

    async def fake_retry(driver, dsn, **kw):
        seen["dsn"] = dsn
        return TResult(ok=True, latency_ms=1.0)

    monkeypatch.setattr(cli, "test_with_retry", fake_retry)
    monkeypatch.setattr(cli, "recommend_sqlserver_driver", lambda: "ODBC Driver 18 for SQL Server")

    conn_str = ("Server=localhost,1433;Database=MiBase-Test;User Id=sa;"
                "Password=FakePass123!;TrustServerCertificate=True;")
    result = runner.invoke(cli.app, ["add"], input=f"sqlserver\naure sqlserver local\ny\n{conn_str}\n")
    assert result.exit_code == 0, result.output
    assert "FakePass123" not in result.output
    # the internal URL carries the boolean already normalized for ODBC
    assert "TrustServerCertificate=yes" in seen["dsn"]
    assert "TrustServerCertificate=True" not in seen["dsn"]

    stored = get_storage().get("aure sqlserver local")
    assert stored is not None and stored.type is DbType.SQLSERVER
    plain = sec.decrypt(stored.conn_enc, stored.encrypted)
    assert "MiBase-Test" in plain and "localhost" in plain


def test_cli_add_rejects_duplicate_alias(data_home, monkeypatch):
    get_storage().add("x", DbType.REDIS, "enc", encrypted=False)
    result = runner.invoke(cli.app, ["add"], input="redis\nx\n")
    assert result.exit_code != 0
    assert "already exists" in result.output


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


def test_mcp_list_and_options(data_home):
    get_storage().add("db beta", DbType.POSTGRES, "enc", encrypted=False)
    out = asyncio.run(mcp_server._list_tool())
    assert out["ok"] and out["connections"][0]["alias"] == "db beta"
    assert out["connections"][0]["type"] == "postgres"
    assert "enc" not in str(out)

    opts = mcp_server._query_options_tool()
    types = [o["type"] for o in opts["options"]]
    assert "postgres|mysql|sqlserver" in types and "mongodb" in types and "redis" in types


def test_mcp_unknown_alias(data_home):
    out = asyncio.run(mcp_server._query_tool("nope", "SELECT 1"))
    assert out["ok"] is False and out["error_kind"] == "validation"
    out = asyncio.run(mcp_server._test_conn_tool("nope"))
    assert out["ok"] is False


def test_mcp_test_conn_updates_status(data_home, monkeypatch):
    from mcp_dbclient import security as sec

    enc, encrypted = sec.encrypt("redis://user:secret@host:6379/0")
    conn = get_storage().add("cache1", DbType.REDIS, enc, encrypted=encrypted)

    class FakeDriver:
        async def test_connection(self, dsn):
            assert dsn == "redis://user:secret@host:6379/0"  # decrypted only here
            return TResult(ok=True, latency_ms=2.0)

    monkeypatch.setattr(mcp_server, "get_driver", lambda t: FakeDriver())
    out = asyncio.run(mcp_server._test_conn_tool("cache1"))
    assert out["ok"] is True and out["alias"] == "cache1"
    assert "secret" not in str(out)
    assert get_storage().get("cache1").last_test_ok is True
