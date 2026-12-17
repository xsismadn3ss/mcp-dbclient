"""DbType -> driver registry."""

from __future__ import annotations

from ..models import DbType
from .base import Driver
from .mongodb import MongoDriver
from .redis import RedisDriver
from .relational import RelationalDriver

_drivers: dict[DbType, Driver] = {
    DbType.POSTGRES: RelationalDriver(DbType.POSTGRES),
    DbType.MYSQL: RelationalDriver(DbType.MYSQL),
    DbType.SQLSERVER: RelationalDriver(DbType.SQLSERVER),
    DbType.MONGODB: MongoDriver(),
    DbType.REDIS: RedisDriver(),
}


def get_driver(db_type: DbType) -> Driver:
    return _drivers[db_type]
