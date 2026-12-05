"""Schema-bound, pooled PostgreSQL connections for Telepus bridge stores."""
from __future__ import annotations

import os
import re
from contextlib import contextmanager
from functools import lru_cache, partial
from typing import Any, Iterable, Sequence

import psycopg
from psycopg_pool import ConnectionPool

from management_common.runtime_configuration import configuration

from .runtime import setting

DEFAULT_SCHEMA = "telepus"
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def schema_name(value: str | None = None) -> str:
    schema = str(value or setting("database_schema") or DEFAULT_SCHEMA).strip()
    if not _SCHEMA_RE.fullmatch(schema):
        raise ValueError(f"invalid Telepus database schema: {schema!r}")
    return schema


def database_url() -> str:
    # Tests run against the isolated server the Portal test suite selects.
    from management_common.portal.database import portal_database_url
    return portal_database_url()


class Row(dict):
    """A result row readable by column name and by position."""

    def __init__(self, names: Sequence[str], values: Sequence[Any]):
        super().__init__(zip(names, values))
        self._values = tuple(values)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


def _row_factory(cursor: psycopg.Cursor) -> Any:
    names = [column.name for column in cursor.description or ()]
    return lambda values: Row(names, values)


def _postgres_sql(sql: str) -> str:
    # Telepus SQL uses ``?`` placeholders and no literal ``%`` or ``?``.
    return sql.replace("%", "%%").replace("?", "%s")


def _configure_schema(schema, connection):
    connection.execute(psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(schema)))
    connection.commit()


@lru_cache(maxsize=8)
def _pool(pid, dsn, schema):
    pool = ConnectionPool(
        conninfo=dsn, min_size=1, max_size=configuration().postgres_domain_pool_size,
        max_idle=configuration().postgres_pool_idle,
        kwargs={"row_factory": _row_factory}, configure=partial(_configure_schema, schema),
        open=False,
    )
    pool.open(wait=True)
    return pool


class Connection:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql: str, params: Iterable[Any] = ()) -> psycopg.Cursor:
        values = tuple(params)
        return self.raw.execute(_postgres_sql(sql), values) if values else self.raw.execute(sql)

    def executescript(self, script: str) -> None:
        self.raw.execute(script)


@contextmanager
def connect(dsn: str, schema: str):
    with _pool(os.getpid(), dsn, schema_name(schema)).connection() as raw:
        yield Connection(raw)
