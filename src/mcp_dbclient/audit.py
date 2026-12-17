"""Auditoría local append-only de operaciones (sin resultados ni secretos)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import config


def record(
    alias: str,
    db_type: str,
    operation: str,
    ok: bool,
    rows_affected: int | None = None,
    error_kind: str | None = None,
) -> None:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "alias": alias,
        "type": db_type,
        "operation": operation,
        "ok": ok,
        "rows_affected": rows_affected,
        "error_kind": error_kind,
    }
    try:
        path: Path = config.audit_path()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass  # la auditoría nunca debe romper la operación principal
