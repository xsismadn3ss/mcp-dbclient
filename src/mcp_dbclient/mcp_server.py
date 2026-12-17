"""MCP server (FastMCP): list / query_options / query / test_conn tools.

The agent only ever sees alias, type and status. Never credentials, hosts or DSNs.
Logic lives in internal functions (_*-tool) so it can be tested without a transport.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import audit, security
from .drivers import get_driver
from .drivers.base import first_word, sanitize_error
from .models import DbClientError, DbType
from .storage import get_storage

mcp = FastMCP("mcp-dbclient")

MAX_ROWS_HARD_LIMIT = 1000


def _decrypt_connection(conn) -> str:
    return security.decrypt(conn.conn_enc, conn.encrypted)


async def _list_tool(check: bool = False) -> dict[str, Any]:
    storage = get_storage()
    connections = storage.list_all()
    items: list[dict[str, Any]] = []
    for conn in connections:
        item: dict[str, Any] = {
            "alias": conn.alias,
            "type": conn.type.value,
            "status": None if conn.last_test_ok is None else ("ok" if conn.last_test_ok else "failed"),
            "last_checked": conn.last_test_at,
        }
        items.append(item)
    if check and connections:
        from .models import TestResult

        async def check_one(conn):
            try:
                dsn = _decrypt_connection(conn)
            except DbClientError as exc:
                return conn, TestResult(ok=False, error=exc.message, error_kind=exc.kind)
            return conn, await get_driver(conn.type).test_connection(dsn)

        results = await asyncio.gather(*(check_one(c) for c in connections))
        by_alias = {}
        for conn, res in results:
            storage.update_last_test(conn.alias, bool(res.ok))
            by_alias[conn.alias] = res
        for item in items:
            res = by_alias[item["alias"]]
            item["status"] = "ok" if res.ok else "failed"
            item["latency_ms"] = res.latency_ms
            if not res.ok:
                item["error"] = res.error
    return {"ok": True, "connections": items}


def _query_options_tool() -> dict[str, Any]:
    return {
        "ok": True,
        "options": [
            {
                "type": "postgres|mysql|sqlserver",
                "format": "Plain-text SQL, ONE statement per call (no intermediate ';'). "
                          "Read and write allowed. ~30s timeout, max_rows defaults to 100.",
                "examples": [
                    "SELECT id, name FROM users WHERE active = 1",
                    "UPDATE users SET name = 'Ana' WHERE id = 7",
                ],
            },
            {
                "type": "redis",
                "format": "One Redis command per call, plain text. Read and write allowed.",
                "examples": ["GET user:1", "SET user:2 '{\"name\":\"Ana\"}'", "SCAN 0 MATCH user:*"],
            },
            {
                "type": "mongodb",
                "format": "JSON object as text with collection, operation and per-operation parameters. "
                          "Operations: find, count, aggregate, insertOne, insertMany, updateOne, updateMany, "
                          "deleteOne, deleteMany. The configured DSN already includes the database.",
                "examples": [
                    '{"collection":"users","operation":"find","filter":{"active":true},"limit":50}',
                    '{"collection":"users","operation":"count","filter":{}}',
                    '{"collection":"users","operation":"insertOne","document":{"name":"Ana"}}',
                ],
            },
        ],
        "notes": [
            "Always use the exact connection alias (see the `list` tool); the server supplies the credentials.",
            "Responses are truncated when they exceed max_rows (check the `truncated` field).",
        ],
    }


async def _query_tool(alias: str, text_query: str, max_rows: int = 100) -> dict[str, Any]:
    storage = get_storage()
    conn = storage.get(alias)
    if conn is None:
        return {"ok": False, "error": f"No connection with alias '{alias}' exists.",
                "error_kind": "validation", "hint": "Use the `list` tool to see available aliases."}
    max_rows = max(1, min(int(max_rows or 100), MAX_ROWS_HARD_LIMIT))
    operation = first_word(text_query) or (
        "JSON" if conn.type is DbType.MONGODB else "QUERY"
    )
    if conn.type is DbType.MONGODB:
        import json as _json

        try:
            operation = str(_json.loads(text_query).get("operation", "JSON"))
        except Exception:
            operation = "JSON"
    try:
        dsn = _decrypt_connection(conn)
        result = await get_driver(conn.type).execute_query(dsn, text_query, max_rows)
    except DbClientError as exc:
        audit.record(conn.alias, conn.type.value, operation, ok=False, error_kind=exc.kind)
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        err = sanitize_error(exc)
        audit.record(conn.alias, conn.type.value, operation, ok=False, error_kind=err.kind)
        return err.to_dict()
    affected = result.rowcount
    if result.rows is not None:
        affected = len(result.rows)
    audit.record(conn.alias, conn.type.value, operation, ok=True, rows_affected=affected)
    return result.to_dict()


async def _test_conn_tool(alias: str) -> dict[str, Any]:
    storage = get_storage()
    conn = storage.get(alias)
    if conn is None:
        return {"ok": False, "error": f"No connection with alias '{alias}' exists.",
                "error_kind": "validation", "hint": "Use the `list` tool to see available aliases."}
    try:
        dsn = _decrypt_connection(conn)
    except DbClientError as exc:
        storage.update_last_test(conn.alias, False)
        return {"ok": False, "alias": conn.alias, **{k: exc.to_dict()[k] for k in ("error", "error_kind", "hint")}}
    result = await get_driver(conn.type).test_connection(dsn)
    storage.update_last_test(conn.alias, result.ok)
    audit.record(conn.alias, conn.type.value, "test_conn", ok=result.ok,
                 error_kind=result.error_kind)
    return {"alias": conn.alias, "type": conn.type.value, **result.to_dict()}


@mcp.tool()
async def list(check: bool = False) -> dict[str, Any]:
    """List configured connections (alias, type and status). check=true pings live."""
    return await _list_tool(check=check)


@mcp.tool()
async def query_options() -> dict[str, Any]:
    """Show the query formats accepted by each database type."""
    return _query_options_tool()


@mcp.tool()
async def query(alias: str, text_query: str, max_rows: int = 100) -> dict[str, Any]:
    """Run a query (read or write) on the connection given by its alias.

    The server resolves the database type from the alias; credentials
    never pass through the agent. Format by type: see `query_options`.
    """
    return await _query_tool(alias, text_query, max_rows=max_rows)


@mcp.tool()
async def test_conn(alias: str) -> dict[str, Any]:
    """Validate the connection given by alias and return its status."""
    return await _test_conn_tool(alias)


def run_server(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8000) -> None:
    from . import config

    print(f"[mcp-dbclient] data: {config.data_dir()}", file=sys.stderr)
    if security.is_degraded():
        print("[mcp-dbclient] WARNING: degraded mode, credentials are stored "
              "UNENCRYPTED (keyring unavailable).", file=sys.stderr)
    if transport == "http":
        print(f"[mcp-dbclient] listening on http://{host}:{port} (streamable-http, "
              "no authentication: use locally only)", file=sys.stderr)
        mcp.settings.host = host
        mcp.settings.port = port
        mcp.run(transport="streamable-http")
    else:
        print("[mcp-dbclient] stdio transport ready", file=sys.stderr)
        mcp.run(transport="stdio")
