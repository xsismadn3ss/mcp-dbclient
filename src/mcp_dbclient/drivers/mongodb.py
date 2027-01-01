"""MongoDB driver (official async pymongo). Query = structured JSON as text."""

from __future__ import annotations

import inspect
import json
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from ..models import DbClientError, QueryResult, TestResult, normalize, redact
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
            "The Mongo query must be valid JSON, e.g. "
            '{"collection":"users","operation":"find","filter":{}}.',
            kind="validation",
        ) from exc
    if not isinstance(spec, dict):
        raise DbClientError("The Mongo query must be a JSON object.", kind="validation")
    collection = spec.get("collection")
    operation = spec.get("operation")
    if not isinstance(collection, str) or not collection:
        raise DbClientError('Missing "collection" (collection name).', kind="validation")
    if operation not in OPERATIONS:
        raise DbClientError(
            f'Unsupported operation: {operation!r}. Use one of: {", ".join(sorted(OPERATIONS))}.',
            kind="validation",
        )
    return spec


def _client(dsn: str) -> AsyncMongoClient:
    return AsyncMongoClient(dsn, serverSelectionTimeoutMS=TIMEOUT_MS)


def _auth_hint_message(exc: BaseException, dsn: str) -> str:
    """Sanitized message; for code 18 adds the common authSource hint."""
    message = redact(str(exc) or type(exc).__name__, dsn)
    if isinstance(exc, OperationFailure) and exc.code == 18:
        message += (
            " (hint: MongoDB authenticates against the database in the DSN path by default; "
            "if this user was created in the 'admin' database, append '?authSource=admin' "
            "to the connection string)"
        )
    return message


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
            except OperationFailure as exc:
                if exc.code == 18:
                    raise DbClientError(_auth_hint_message(exc, dsn), kind="auth") from exc
                raise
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
                    "The Mongo DSN must include the database name "
                    "(mongodb://host:27017/db_name).",
                    kind="validation",
                )
            coll = db[spec["collection"]]
            operation = spec["operation"]
            filter_ = spec.get("filter") or {}
            try:
                limit = int(spec.get("limit") or _DEFAULT_LIMIT)
            except (TypeError, ValueError):
                raise DbClientError('"limit" must be a positive integer.', kind="validation") from None
            if limit < 1:
                raise DbClientError('"limit" must be a positive integer.', kind="validation")

            if operation == "find":
                cursor = coll.find(filter_, spec.get("projection"))
                if spec.get("sort"):
                    cursor = cursor.sort(spec["sort"])
                # Fetch one extra document to detect truncation, but never
                # return more than the requested limit (or max_rows).
                effective = min(limit, max_rows)
                docs = await _collect(cursor.limit(effective + 1), effective)
                truncated = len(docs) > effective
                rows = [normalize(d) for d in docs[:effective]]
                return QueryResult(rows=rows, truncated=truncated)
            if operation == "count":
                count = await coll.count_documents(filter_)
                return QueryResult(value={"count": count}, rowcount=1)
            if operation == "aggregate":
                pipeline = spec.get("pipeline")
                if not isinstance(pipeline, list):
                    raise DbClientError('"aggregate" requires "pipeline": [...].', kind="validation")
                cursor = coll.aggregate(pipeline)
                if inspect.isawaitable(cursor):
                    cursor = await cursor
                docs = await _collect(cursor, max_rows + 1)
                truncated = len(docs) > max_rows
                return QueryResult(rows=[normalize(d) for d in docs[:max_rows]], truncated=truncated)
            if operation == "insertOne":
                document = spec.get("document")
                if not isinstance(document, dict):
                    raise DbClientError('"insertOne" requires "document": {...}.', kind="validation")
                res = await coll.insert_one(document)
                return QueryResult(value={"inserted_id": normalize(res.inserted_id)}, rowcount=1)
            if operation == "insertMany":
                documents = spec.get("documents")
                if not isinstance(documents, list) or not documents:
                    raise DbClientError('"insertMany" requires "documents": [{...}, ...].', kind="validation")
                res = await coll.insert_many(documents)
                return QueryResult(
                    value={"inserted_ids": [normalize(i) for i in res.inserted_ids]},
                    rowcount=res.inserted_count,
                )
            if operation in ("updateOne", "updateMany"):
                update = spec.get("update")
                if not isinstance(update, dict):
                    raise DbClientError(f'"{operation}" requires "update": {{"$set": {{...}}}}.', kind="validation")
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
        except OperationFailure as exc:
            if exc.code == 18:
                raise DbClientError(_auth_hint_message(exc, dsn), kind="auth") from exc
            raise sanitize_error(exc, dsn) from exc
        except Exception as exc:
            raise sanitize_error(exc, dsn) from exc
        finally:
            await _close(client)
