"""Driver Redis (redis.asyncio oficial). Un comando por llamada."""

from __future__ import annotations

import shlex

import redis.asyncio as aioredis

from ..models import DbClientError, QueryResult, TestResult, normalize
from .base import sanitize_error, timed_test

TIMEOUT = 10


def parse_command(text: str) -> list[str]:
    parts = shlex.split(text.strip())
    if not parts:
        raise DbClientError("El comando está vacío.", kind="validation")
    return parts


def _client(dsn: str) -> aioredis.Redis:
    return aioredis.Redis.from_url(
        dsn,
        decode_responses=False,
        socket_timeout=TIMEOUT,
        socket_connect_timeout=TIMEOUT,
    )


class RedisDriver:
    async def test_connection(self, dsn: str) -> TestResult:
        async def run():
            client = _client(dsn)
            try:
                await client.ping()
            finally:
                await client.aclose()

        return await timed_test(run, secret=dsn)

    async def execute_query(self, dsn: str, text: str, max_rows: int) -> QueryResult:
        parts = parse_command(text)
        client = _client(dsn)
        try:
            raw = await client.execute_command(*parts)
        except DbClientError:
            raise
        except Exception as exc:
            raise sanitize_error(exc, dsn) from exc
        finally:
            await client.aclose()
        value = normalize(raw)
        if isinstance(value, list):
            truncated = len(value) > max_rows
            return QueryResult(value=value[:max_rows], rowcount=len(value[:max_rows]), truncated=truncated)
        return QueryResult(value=value, rowcount=1 if value is not None else 0)
