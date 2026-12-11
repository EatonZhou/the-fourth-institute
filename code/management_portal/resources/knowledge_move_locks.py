"""Serialize knowledge edits, deletes and moves by stable identity across processes."""
import hashlib
import threading
from contextlib import contextmanager

from .registry_store import get_registry_store

_local = threading.local()


@contextmanager
def knowledge_identity_lock(resource_id):
    db = get_registry_store().database
    digest = hashlib.sha256(f"{db.schema}:knowledge:{resource_id}".encode()).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    # A move may fence 100 identities. Nested locks share the operation's session
    # while registry commits and their post-commit projections remain independent.
    session = getattr(_local, "session", None)
    if session is None:
        with db.advisory_lock(key, yield_session=True) as session:
            _local.session = session
            try:
                yield
            finally:
                del _local.session
    else:
        session.execute("SELECT pg_advisory_lock(%s)", (key,))
        try:
            yield
        finally:
            session.execute("SELECT pg_advisory_unlock(%s)", (key,))
