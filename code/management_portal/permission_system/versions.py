"""Committed permission and identity versions, invalidated by local writes and LISTEN."""
from functools import lru_cache
from threading import Lock

from management_common.state.notifications import generations


class LocalVersion:
    def __init__(self):
        self.generation = 0
        self.lock = Lock()

    def advance(self):
        with self.lock:
            self.generation += 1


@lru_cache(maxsize=128)
def _local_version(dsn, key):
    return LocalVersion()


def invalidate_after_commit(database, domain, connection):
    version = _local_version(database.dsn, f"{database.schema}:{domain}:*")
    database.after_commit(version.advance, connection=connection)


class VersionReader:
    def __init__(self, database, domain, read):
        self.database = database
        self.key = f"{database.schema}:{domain}:*"
        self.read = read
        self.lock = Lock()
        self.local = _local_version(database.dsn, self.key)
        self.generation = -1
        self.token = None
        self.value = None

    def get(self):
        if self.database._current_connection() is not None:
            return self.read()
        clock = generations(self.database.dsn)
        with self.lock:
            generation = self.local.generation
            if self.generation == generation and clock.current(self.token):
                return self.value
            token = clock.snapshot(self.key)
            value = self.read()
            self.generation = generation
            self.token = token
            self.value = value
            return value
