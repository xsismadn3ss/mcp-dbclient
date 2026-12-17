"""Modelos compartidos: tipos de motor, conexión, errores y normalización."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum
from typing import Any


class DbType(StrEnum):
    POSTGRES = "postgres"
    MYSQL = "mysql"
    SQLSERVER = "sqlserver"
    MONGODB = "mongodb"
    REDIS = "redis"

    @property
    def label(self) -> str:
        return {
            DbType.POSTGRES: "PostgreSQL",
            DbType.MYSQL: "MySQL",
            DbType.SQLSERVER: "SQL Server",
            DbType.MONGODB: "MongoDB",
            DbType.REDIS: "Redis",
        }[self]

    @property
    def is_relational(self) -> bool:
        return self in (DbType.POSTGRES, DbType.MYSQL, DbType.SQLSERVER)

    @property
    def default_port(self) -> int | None:
        return {
            DbType.POSTGRES: 5432,
            DbType.MYSQL: 3306,
            DbType.SQLSERVER: 1433,
        }.get(self)

    @property
    def dialect_driver(self) -> str | None:
        """Drivername de SQLAlchemy para los relacionales (invisible al usuario)."""
        return {
            DbType.POSTGRES: "postgresql+psycopg",
            DbType.MYSQL: "mysql+pymysql",
            DbType.SQLSERVER: "mssql+pyodbc",
        }.get(self)


@dataclass
class Connection:
    alias: str
    type: DbType
    conn_enc: str  # DSN/URL tal como está guardada (cifrada o, en modo degradado, en claro)
    encrypted: bool = True
    created_at: str = ""
    updated_at: str = ""
    last_test_ok: bool | None = None
    last_test_at: str | None = None


class DbClientError(Exception):
    """Error clasificado: kind ∈ network|auth|validation|query|unknown.

    Solo los de kind 'network' son reintentables en el flujo de `add`.
    """

    def __init__(self, message: str, kind: str = "unknown"):
        super().__init__(message)
        self.message = message
        self.kind = kind

    @property
    def retryable(self) -> bool:
        return self.kind == "network"

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.message, "error_kind": self.kind, "hint": hint_for(self.kind)}


def hint_for(kind: str) -> str:
    return {
        "network": "Revisa host/puerto, que el servidor esté arriba, VPN/firewall y timeouts.",
        "auth": "Revisa usuario/contraseña y permisos del usuario en ese servidor.",
        "validation": "Revisa el formato de la consulta según query_options.",
        "query": "La consulta fue rechazada por el servidor; revisa sintaxis y objetos (tablas/colecciones/claves).",
    }.get(kind, "Revisa la configuración de la conexión con `dbclient list --test`.")


_NETWORK_MARKERS = (
    "timeout", "timed out", "connection refused", "could not connect", "failed to connect",
    "name or service not known", "nodename nor servname", "temporary failure", "unreachable",
    "connection reset", "eof occurred", "server selection", "network is unreachable",
    "no route to host", "connection attempt failed", "login timeout", "08001", "08s01",
    "hyt00", "hyt01", "timeout expired", "connecting to", "rechaz",
)
_AUTH_MARKERS = (
    "password authentication failed", "access denied", "invalid password", "login failed",
    "authentication failed", "28000", "1045", "18456", "28p01", "invalid username",
    "user '" ,
)


def classify_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".lower()
    if "invalid connection option" in text or "programmingerror" in text:
        return "validation"
    if any(m in text for m in _AUTH_MARKERS):
        return "auth"
    if any(m in text for m in _NETWORK_MARKERS):
        return "network"
    return "unknown"


_PASSWORD_RE = re.compile(r"(?i)(password\s*[=:]\s*)[^\s;@&]+")
_URI_PASS_RE = re.compile(r"(://[^:/@\s]+:)[^@/\s]+@")


def redact(text: str, secret: str | None = None) -> str:
    """Quita secretos de un texto (errores/logs) antes de mostrarlo/guardarlo."""
    if secret:
        text = text.replace(secret, "***")
    text = _URI_PASS_RE.sub(r"\1***@", text)
    text = _PASSWORD_RE.sub(r"\1***", text)
    return text


def normalize(value: Any) -> Any:
    """Convierte valores de drivers a tipos serializables en JSON."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"__bytes_hex__": raw.hex()}
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [normalize(v) for v in value]
    # ObjectId de pymongo y similares: por nombre de clase, sin importar el driver.
    if type(value).__name__ == "ObjectId":
        return str(value)
    return str(value)


@dataclass
class TestResult:
    ok: bool
    latency_ms: float | None = None
    error: str | None = None
    error_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "latency_ms": self.latency_ms}
        if not self.ok:
            out["error"] = self.error
            out["error_kind"] = self.error_kind
            out["hint"] = hint_for(self.error_kind or "unknown")
        return out


@dataclass
class QueryResult:
    rows: list[dict[str, Any]] | None = None
    columns: list[str] = field(default_factory=list)
    value: Any = None
    rowcount: int | None = None
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        if self.rows is not None:
            return {
                "ok": True,
                "kind": "rows",
                "columns": self.columns,
                "rows": self.rows,
                "row_count": len(self.rows),
                "truncated": self.truncated,
            }
        return {
            "ok": True,
            "kind": "value",
            "value": self.value,
            "rows_affected": self.rowcount,
        }
