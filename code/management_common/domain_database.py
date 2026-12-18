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
    def transaction(self, key: str | None = None, *, shared: bool = False):
        with self.database.transaction() as connection:
            if key is not None:
                lock = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
                connection.execute(
                    f"SELECT {lock}(hashtextextended(current_schema() || ':' || %s, 0))",
                    (self.owner + ':' + key,),
                )
            yield connection

    def read(self):
        """Join a live transaction, otherwise enforce read-only on the server."""
        return self.database.read()
