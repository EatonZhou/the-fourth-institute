"""Connection and DDL lifecycle for domain-owned relational tables."""
from __future__ import annotations

from contextlib import contextmanager

from .portal.database import portal_database


class DomainDatabase:
    def __init__(self, schema: str, owner: str, ddl: str):
        self.database = portal_database(schema=schema)
        self.owner = owner
        self.ddl = ddl

    def install(self):
        """Apply current declarations explicitly, before serving domain work."""
        with self.database.install_schema() as connection:
            connection.executescript(self.ddl)

    @contextmanager
    def transaction(self, key: str | None = None):
        with self.database.transaction() as connection:
            if key is not None:
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0))", (self.owner + ':' + key,))
            yield connection

    @contextmanager
    def read(self):
        with self.database.read_current() as connection:
            yield connection
