"""Driver MongoDB (pymongo async oficial). Query = JSON estructurado en texto."""

from __future__ import annotations

import inspect
import json
from typing import Any

from pymongo import AsyncMongoClient

from ..models import DbClientError, QueryResult, TestResult, normalize
from .base import sanitize_error, timed_test

TIMEOUT_MS = 10_000
OPERATIONS = {
    "find", "count", "aggregate",
    "insertOne", "insertMany", "updateOne", "updateMany", "deleteOne", "deleteMany",
}
_DEFAULT_LIMIT = 100


def parse_query(text: str) -> dict[str, Any]:
    try:
        spec = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DbClientError(
            "La consulta Mongo debe ser JSON válido, p. ej. "
            '{"collection":"users","operation":"find","filter":{}}.',
            kind="validation",
        ) from exc
    if not isinstance(spec, dict):
        raise DbClientError("La consulta Mongo debe ser un objeto JSON.", kind="validation")
    collection = spec.get("collection")
    operation = spec.get("operation")
    if not isinstance(collection, str) or not collection:
        raise DbClientError('Falta "collection" (nombre de la colección).', kind="validation")
    if operation not in OPERATIONS:
        raise DbClientError(
            f'Operación no soportada: {operation!r}. Usa una de: {", ".join(sorted(OPERATIONS))}.',
            kind="validation",
        )
    return spec


def _client(dsn: str) -> AsyncMongoClient:
    return AsyncMongoClient(dsn, serverSelectionTimeoutMS=TIMEOUT_MS)


async def _close(client: AsyncMongoClient) -> None:
    result = client.close()
    if inspect.isawaitable(result):
        await result


async def _collect(cursor: Any, max_rows: int) -> list[Any]:
    docs: list[Any] = []
    async for doc in cursor:
        docs.append(doc)
        if len(docs) > max_rows:
            break
    return docs


class MongoDriver:
    async def test_connection(self, dsn: str) -> TestResult:
        async def run():
            client = _client(dsn)
            try:
                await client.admin.command("ping")
            finally:
                await _close(client)

        return await timed_test(run, secret=dsn)

    async def execute_query(self, dsn: str, text: str, max_rows: int) -> QueryResult:
        spec = parse_query(text)
        client = _client(dsn)
        try:
            db = client.get_default_database()
            if db is None:
                raise DbClientError(
                    "La DSN de Mongo debe incluir el nombre de la base de datos "
                    "(mongodb://host:27017/nombre_db).",
                    kind="validation",
                )
            coll = db[spec["collection"]]
            operation = spec["operation"]
            filter_ = spec.get("filter") or {}
            limit = int(spec.get("limit") or _DEFAULT_LIMIT)

            if operation == "find":
                cursor = coll.find(filter_, spec.get("projection"))
                if spec.get("sort"):
                    cursor = cursor.sort(spec["sort"])
                docs = await _collect(cursor.limit(limit + 1), max_rows)
                truncated = len(docs) > max_rows
                rows = [normalize(d) for d in docs[:max_rows]]
                return QueryResult(rows=rows, truncated=truncated)
            if operation == "count":
                count = await coll.count_documents(filter_)
                return QueryResult(value={"count": count}, rowcount=1)
            if operation == "aggregate":
                pipeline = spec.get("pipeline")
                if not isinstance(pipeline, list):
                    raise DbClientError('"aggregate" requiere "pipeline": [...].', kind="validation")
                cursor = coll.aggregate(pipeline)
                if inspect.isawaitable(cursor):
                    cursor = await cursor
                docs = await _collect(cursor, max_rows + 1)
                truncated = len(docs) > max_rows
                return QueryResult(rows=[normalize(d) for d in docs[:max_rows]], truncated=truncated)
            if operation == "insertOne":
                document = spec.get("document")
                if not isinstance(document, dict):
                    raise DbClientError('"insertOne" requiere "document": {...}.', kind="validation")
                res = await coll.insert_one(document)
                return QueryResult(value={"inserted_id": normalize(res.inserted_id)}, rowcount=1)
            if operation == "insertMany":
                documents = spec.get("documents")
                if not isinstance(documents, list) or not documents:
                    raise DbClientError('"insertMany" requiere "documents": [{...}, ...].', kind="validation")
                res = await coll.insert_many(documents)
                return QueryResult(
                    value={"inserted_ids": [normalize(i) for i in res.inserted_ids]},
                    rowcount=res.inserted_count,
                )
            if operation in ("updateOne", "updateMany"):
                update = spec.get("update")
                if not isinstance(update, dict):
                    raise DbClientError(f'"{operation}" requiere "update": {{"$set": {{...}}}}.', kind="validation")
                method = coll.update_one if operation == "updateOne" else coll.update_many
                res = await method(filter_, update)
                return QueryResult(
                    value={"matched": res.matched_count, "modified": res.modified_count},
                    rowcount=res.modified_count,
                )
            # deleteOne / deleteMany
            method = coll.delete_one if operation == "deleteOne" else coll.delete_many
            res = await method(filter_)
            return QueryResult(value={"deleted": res.deleted_count}, rowcount=res.deleted_count)
        except DbClientError:
            raise
        except Exception as exc:
            raise sanitize_error(exc, dsn) from exc
        finally:
            await _close(client)
