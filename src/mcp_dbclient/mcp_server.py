"""Servidor MCP (FastMCP): tools list / query_options / query / test_conn.

El agente solo ve alias, tipo y estado. Nunca credenciales, hosts ni DSN.
La lógica vive en funciones internas (_*-tool) para poder testearlas sin transporte.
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
                "format": "SQL en texto plano, UNA sola sentencia por llamada (sin ';' intermedios). "
                          "Lectura y escritura permitidas. Timeout 30s aprox, max_rows por defecto 100.",
                "examples": [
                    "SELECT id, nombre FROM usuarios WHERE activo = 1",
                    "UPDATE usuarios SET nombre = 'Ana' WHERE id = 7",
                ],
            },
            {
                "type": "redis",
                "format": "Un comando Redis por llamada, en texto plano. Lectura y escritura.",
                "examples": ["GET usuario:1", "SET usuario:2 '{\"nombre\":\"Ana\"}'", "SCAN 0 MATCH usuario:*"],
            },
            {
                "type": "mongodb",
                "format": "Objeto JSON como texto con collection, operation y parámetros según la operación. "
                          "Operaciones: find, count, aggregate, insertOne, insertMany, updateOne, updateMany, "
                          "deleteOne, deleteMany. La DSN configurada ya trae la base de datos.",
                "examples": [
                    '{"collection":"usuarios","operation":"find","filter":{"activo":true},"limit":50}',
                    '{"collection":"usuarios","operation":"count","filter":{}}',
                    '{"collection":"usuarios","operation":"insertOne","document":{"nombre":"Ana"}}',
                ],
            },
        ],
        "notes": [
            "Usa siempre el alias exacto de la conexión (ver tool `list`); las credenciales las pone el servidor.",
            "Las respuestas vienen truncadas si superan max_rows (revisa el campo `truncated`).",
        ],
    }


async def _query_tool(alias: str, text_query: str, max_rows: int = 100) -> dict[str, Any]:
    storage = get_storage()
    conn = storage.get(alias)
    if conn is None:
        return {"ok": False, "error": f"No existe una conexión con alias '{alias}'.",
                "error_kind": "validation", "hint": "Usa el tool `list` para ver los alias disponibles."}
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
        return {"ok": False, "error": f"No existe una conexión con alias '{alias}'.",
                "error_kind": "validation", "hint": "Usa el tool `list` para ver los alias disponibles."}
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
    """Listar conexiones configuradas (alias, tipo y estado). check=true pingea en vivo."""
    return await _list_tool(check=check)


@mcp.tool()
async def query_options() -> dict[str, Any]:
    """Mostrar los formatos de consulta aceptados por cada tipo de base de datos."""
    return _query_options_tool()


@mcp.tool()
async def query(alias: str, text_query: str, max_rows: int = 100) -> dict[str, Any]:
    """Ejecutar una consulta (lectura o escritura) en la conexión indicada por su alias.

    El tipo de base lo resuelve el servidor desde el alias; las credenciales
    nunca pasan por el agente. Formato según el tipo: ver `query_options`.
    """
    return await _query_tool(alias, text_query, max_rows=max_rows)


@mcp.tool()
async def test_conn(alias: str) -> dict[str, Any]:
    """Validar la conexión indicada por alias y devolver su estado."""
    return await _test_conn_tool(alias)


def run_server(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8000) -> None:
    from . import config

    print(f"[mcp-dbclient] datos: {config.data_dir()}", file=sys.stderr)
    if security.is_degraded():
        print("[mcp-dbclient] ADVERTENCIA: modo degradado, las credenciales se guardan "
              "SIN cifrar (keyring no disponible).", file=sys.stderr)
    if transport == "http":
        print(f"[mcp-dbclient] escuchando en http://{host}:{port} (streamable-http, "
              "sin autenticación: úsalo solo en local)", file=sys.stderr)
        mcp.settings.host = host
        mcp.settings.port = port
        mcp.run(transport="streamable-http")
    else:
        print("[mcp-dbclient] transporte stdio listo", file=sys.stderr)
        mcp.run(transport="stdio")
