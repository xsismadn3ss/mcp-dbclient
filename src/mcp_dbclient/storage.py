"""Repositorio SQLite de conexiones (archivo portable entre Windows y Linux)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from . import config
from .models import Connection, DbType

SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(alias: str) -> str:
    return alias.strip()


class Storage:
    def __init__(self, path: str | None = None):
        self.path = path or str(config.db_path())
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS connections (
                    alias TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    conn_enc TEXT NOT NULL,
                    encrypted INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_test_ok INTEGER,
                    last_test_at TEXT
                );
                """
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @staticmethod
    def _row_to_connection(row: sqlite3.Row) -> Connection:
        return Connection(
            alias=row["alias"],
            type=DbType(row["type"]),
            conn_enc=row["conn_enc"],
            encrypted=bool(row["encrypted"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_test_ok=None if row["last_test_ok"] is None else bool(row["last_test_ok"]),
            last_test_at=row["last_test_at"],
        )

    def list_all(self) -> list[Connection]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM connections ORDER BY lower(alias)").fetchall()
        return [self._row_to_connection(r) for r in rows]

    def get(self, alias: str) -> Connection | None:
        target = _norm(alias).lower()
        for conn in self.list_all():
            if conn.alias.lower() == target:
                return conn
        return None

    def add(self, alias: str, db_type: DbType, conn_enc: str, encrypted: bool) -> Connection:
        alias = _norm(alias)
        if not alias:
            raise ValueError("El alias no puede estar vacío.")
        if self.get(alias) is not None:
            raise ValueError(f"Ya existe una conexión con el alias '{alias}'.")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO connections(alias, type, conn_enc, encrypted, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (alias, db_type.value, conn_enc, int(encrypted), now, now),
            )
        created = self.get(alias)
        assert created is not None
        return created

    def remove(self, alias: str) -> Connection | None:
        existing = self.get(alias)
        if existing is None:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM connections WHERE lower(alias) = lower(?)", (existing.alias,))
        return existing

    def update_last_test(self, alias: str, ok: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE connections SET last_test_ok = ?, last_test_at = ?, updated_at = ? "
                "WHERE lower(alias) = lower(?)",
                (int(ok), _now(), _now(), _norm(alias)),
            )


def get_storage() -> Storage:
    return Storage()
