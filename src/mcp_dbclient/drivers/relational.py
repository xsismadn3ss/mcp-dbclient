"""Driver relacional genérico (PostgreSQL/MySQL/SQL Server) vía SQLAlchemy.

Sync por diseño (los dialectos async, p. ej. aioodbc, son los menos maduros);
el llamador async lo ejecuta con asyncio.to_thread.
"""

from __future__ import annotations

import asyncio
import platform
import re

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from ..models import DbClientError, DbType, QueryResult, TestResult, normalize, redact
from .base import sanitize_error, timed_test

CONNECT_TIMEOUT = 10


# ---------------------------------------------------------------- URL por componentes

def parse_extra_params(raw: str) -> dict[str, str]:
    """'TrustServerCertificate=yes;timeout=30' -> dict. Vacío -> {}."""
    out: dict[str, str] = {}
    for part in (raw or "").replace(",", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise DbClientError(f"Parámetro extra inválido: '{part}' (formato clave=valor).", kind="validation")
        key, value = part.split("=", 1)
        out[key.strip()] = value.strip()
    return out


# Claves ODBC cuyos booleanos el driver SOLO acepta como yes/no (no True/False de ADO.NET).
_ODBC_BOOL_KEYS = {"trustservercertificate", "encrypt", "trusted_connection", "mars_connection"}


def normalize_odbc_bool(value: str) -> str:
    lowered = value.strip().lower()
    if lowered in ("true", "1", "yes", "y"):
        return "yes"
    if lowered in ("false", "0", "no", "n"):
        return "no"
    return value


def build_url(db_type: DbType, host: str, port: int, username: str, password: str,
              database: str, extra: dict[str, str] | None = None) -> URL:
    drivername = db_type.dialect_driver
    assert drivername is not None
    query = dict(extra or {})
    if db_type is DbType.SQLSERVER:
        for key in list(query):
            if key.lower() in _ODBC_BOOL_KEYS:
                query[key] = normalize_odbc_bool(query[key])
    if db_type is DbType.SQLSERVER and "driver" not in {k.lower() for k in query}:
        driver = recommend_sqlserver_driver()
        if driver:
            query["driver"] = driver
    return URL.create(
        drivername=drivername,
        username=username or None,
        password=password or None,
        host=host,
        port=port,
        database=database or None,
        query=query,
    )


def _split_ado_segments(text: str) -> list[str]:
    """Parte por ';' respetando valores entrecomillados (\"...\" o '...', con escape doblando la comilla)."""
    segments: list[str] = []
    current: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            current.append(ch)
            if ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote:  # comilla escapada
                    current.append(text[i + 1])
                    i += 1
                else:
                    quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            current.append(ch)
        elif ch == ";":
            segments.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    if current:
        segments.append("".join(current))
    return segments


def _ado_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        return inner.replace(value[0] * 2, value[0])
    return value


_ADO_ALIASES = {
    "server": "server", "data source": "server", "address": "server", "addr": "server",
    "network address": "server", "tcp": "server",
    "database": "database", "initial catalog": "database",
    "user id": "username", "uid": "username", "user": "username", "userid": "username",
    "password": "password", "pwd": "password",
    "integrated security": "trusted", "trusted_connection": "trusted",
    "trustservercertificate": "TrustServerCertificate",
    "encrypt": "Encrypt",
}


def build_url_from_ado_net(text: str) -> URL:
    """Convierte una cadena ADO.NET de SQL Server a URL de SQLAlchemy.

    Acepta p. ej.: Server=host,1433;Database=db;User Id=sa;Password=...;TrustServerCertificate=True;
    """
    fields: dict[str, str] = {}
    extra: dict[str, str] = {}
    for segment in _split_ado_segments(text):
        if "=" not in segment:
            continue
        key, raw_value = segment.split("=", 1)
        canonical = _ADO_ALIASES.get(key.strip().lower())
        value = _ado_value(raw_value)
        if canonical in ("server", "database", "username", "password"):
            fields[canonical] = value
        elif canonical == "trusted":
            if value.strip().lower() in ("true", "sspi", "yes", "1"):
                extra["Trusted_Connection"] = "yes"
        elif canonical:
            extra[canonical] = value
        elif key.strip():
            extra[key.strip()] = value

    server = fields.get("server", "")
    database = fields.get("database", "")
    missing = [name for name, val in (("Server", server), ("Database", database)) if not val]
    trusted = extra.get("Trusted_Connection") == "yes"
    if not trusted:
        if not fields.get("username"):
            missing.append("User Id")
        if not fields.get("password"):
            missing.append("Password")
    if missing:
        raise DbClientError(
            f"Cadena de conexión incompleta: falta {', '.join(missing)}. "
            "Formato esperado: Server=host,puerto;Database=nombre;User Id=usuario;Password=contraseña;",
            kind="validation",
        )
    if "\\" in server:
        raise DbClientError(
            "El servidor indica una instancia con nombre (host\\INSTANCIA). "
            "Usa el alta por componentes con host y puerto explícitos (host,puerto).",
            kind="validation",
        )
    host, port = server, 1433
    if "," in server:
        host_part, port_part = server.rsplit(",", 1)
        try:
            port = int(port_part.strip())
            host = host_part.strip()
        except ValueError:
            raise DbClientError(f"Puerto inválido en Server: '{server}'.", kind="validation") from None
    return build_url(
        DbType.SQLSERVER, host, port,
        fields.get("username", ""), fields.get("password", ""),
        database, extra,
    )


def recommend_sqlserver_driver() -> str | None:
    """El driver ODBC de SQL Server más nuevo instalado en esta máquina (Win/Linux)."""
    try:
        import pyodbc

        candidates = [d for d in pyodbc.drivers() if "sql server" in d.lower()]
    except Exception:
        return None
    if not candidates:
        return None

    def version_key(name: str) -> int:
        match = re.search(r"(\d+)", name)
        return int(match.group(1)) if match else 0

    return sorted(candidates, key=version_key)[-1]


def sqlserver_driver_help() -> str:
    if platform.system() == "Windows":
        return ("No se encontró el controlador ODBC de SQL Server. Instala el "
                "'Microsoft ODBC Driver 18 for SQL Server' (búscalo como descarga "
                "oficial de Microsoft) y vuelve a intentarlo.")
    return ("No se encontró el controlador ODBC de SQL Server. En Linux instala: "
            "sudo apt install unixodbc msodbcsql18 (paquete de Microsoft; "
            "puede requerir agregar el repo de Microsoft). Luego verifica con "
            "`odbcinst -q -d` y vuelve a intentarlo.")


# ---------------------------------------------------------------- ejecución

def validate_single_statement(sql: str) -> str:
    stripped = sql.strip()
    if not stripped:
        raise DbClientError("La consulta está vacía.", kind="validation")
    body = stripped[:-1] if stripped.endswith(";") else stripped
    if ";" in body:
        raise DbClientError(
            "Solo se permite una sentencia por llamada (sin ';' intermedios). "
            "Ejecuta las sentencias por separado.",
            kind="validation",
        )
    return body


def _connect_args_for(dsn: str) -> dict:
    """connect_args difieren por DBAPI: psycopg/pymysql usan connect_timeout; pyodbc usa timeout."""
    from sqlalchemy.engine import make_url

    try:
        drivername = make_url(dsn).drivername
    except Exception:
        return {"timeout": CONNECT_TIMEOUT}
    if drivername.startswith(("postgresql", "mysql")):
        return {"connect_timeout": CONNECT_TIMEOUT}
    if drivername.startswith("mssql"):
        return {"timeout": CONNECT_TIMEOUT}
    return {}


def _engine_for(dsn: str):
    return create_engine(dsn, connect_args=_connect_args_for(dsn), pool_pre_ping=True)


def _test_sync(dsn: str) -> None:
    engine = _engine_for(dsn)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        engine.dispose()


def _execute_sync(dsn: str, sql: str, max_rows: int) -> QueryResult:
    sql = validate_single_statement(sql)
    engine = _engine_for(dsn)
    try:
        with engine.begin() as conn:  # begin() hace commit en escrituras
            result = conn.execute(text(sql))
            if result.returns_rows:
                columns = list(result.keys())
                fetched = result.fetchmany(max_rows + 1)
                truncated = len(fetched) > max_rows
                rows = [
                    {columns[i]: normalize(v) for i, v in enumerate(row)}
                    for row in fetched[:max_rows]
                ]
                return QueryResult(rows=rows, columns=[str(c) for c in columns], truncated=truncated)
            rc = result.rowcount
            return QueryResult(value=None, rowcount=rc if (rc is not None and rc >= 0) else 0)
    finally:
        engine.dispose()


class RelationalDriver:
    def __init__(self, db_type: DbType):
        self.db_type = db_type

    async def test_connection(self, dsn: str) -> TestResult:
        async def run():
            await asyncio.to_thread(_test_sync, dsn)

        result = await timed_test(run, secret=dsn)
        if not result.ok and result.error:
            result.error = redact(result.error, dsn)
        return result

    async def execute_query(self, dsn: str, sql: str, max_rows: int) -> QueryResult:
        try:
            return await asyncio.to_thread(_execute_sync, dsn, sql, max_rows)
        except DbClientError:
            raise
        except Exception as exc:
            raise sanitize_error(exc, dsn) from exc
