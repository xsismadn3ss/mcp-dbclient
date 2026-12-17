"""Interfaz común de drivers + helper de retry para test de conexión."""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any, Protocol

from ..models import DbClientError, QueryResult, TestResult, classify_error, redact


class Driver(Protocol):
    async def test_connection(self, dsn: str) -> TestResult: ...
    async def execute_query(self, dsn: str, text: str, max_rows: int) -> QueryResult: ...


def sanitize_error(exc: BaseException, secret: str | None = None) -> DbClientError:
    kind = classify_error(exc)
    message = redact(str(exc) or type(exc).__name__, secret)
    return DbClientError(message, kind=kind)


async def timed_test(coro_factory, secret: str | None = None) -> TestResult:
    """Ejecuta un test y mide latencia; nunca lanza, devuelve TestResult."""
    start = time.perf_counter()
    try:
        await coro_factory()
        return TestResult(ok=True, latency_ms=round((time.perf_counter() - start) * 1000, 1))
    except Exception as exc:  # noqa: BLE001 - se convierte en resultado
        err = sanitize_error(exc, secret)
        return TestResult(ok=False, latency_ms=round((time.perf_counter() - start) * 1000, 1),
                          error=err.message, error_kind=err.kind)


async def test_with_retry(driver: Driver, dsn: str, attempts: int = 4, base_delay: float = 0.8) -> TestResult:
    """Reintenta solo ante errores de red/timeout (no ante auth ni validación)."""
    result: TestResult | None = None
    for i in range(attempts):
        result = await driver.test_connection(dsn)
        if result.ok or result.error_kind != "network" or i == attempts - 1:
            return result
        delay = base_delay * (2 ** i)
        print(f"Conexión lenta o inestable; reintentando en {delay:.1f}s "
              f"(intento {i + 2}/{attempts})...", file=sys.stderr)
        await asyncio.sleep(delay)
    assert result is not None
    return result


def first_word(text: str) -> str:
    parts = text.strip().split()
    return parts[0].upper() if parts else ""
