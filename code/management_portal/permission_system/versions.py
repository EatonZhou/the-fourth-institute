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
        self.local = _local_version(database.dsn, self.key)
        self._entry = None

    def get(self):
        if self.database._current_connection() is not None:
            return self.read()
        clock = generations(self.database.dsn)
        generation = self.local.generation
        entry = self._entry
        if entry is not None and entry[0] == generation and clock.current(entry[1]):
            return entry[2]
        token = clock.snapshot(self.key)
        value = self.read()
        self._entry = (generation, token, value)
        return value
