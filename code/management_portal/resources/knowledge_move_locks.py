"""Serialize knowledge edits, deletes and moves by stable identity across processes."""
import hashlib
import threading
from contextlib import contextmanager, nullcontext

from management_common.knowledge.resource_types import MUTABLE_RESOURCE_TYPES

from .registry_store import get_registry_store

_local = threading.local()


@contextmanager
def knowledge_identity_lock(resource_id, *, shared=False):
    db = get_registry_store().database
    digest = hashlib.sha256(f"{db.schema}:knowledge:{resource_id}".encode()).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    # A move may fence 100 identities. Nested locks share the operation's session
    # while registry commits and their post-commit projections remain independent.
    session = getattr(_local, "session", None)
    if session is None and shared:
        with db.advisory_lock(key, shared=True):
            yield
    elif session is None:
        with db.advisory_lock(key, shared=shared, yield_session=True) as session:
            _local.session = session
            try:
                yield
            finally:
                del _local.session
    else:
        suffix = "_shared" if shared else ""
        session.execute(f"SELECT pg_advisory_lock{suffix}(%s)", (key,))
        try:
            yield
        finally:
            session.execute(f"SELECT pg_advisory_unlock{suffix}(%s)", (key,))


def content_read_lock(parsed):
    if parsed.resource_type in MUTABLE_RESOURCE_TYPES:
        return knowledge_identity_lock(parsed.root_id, shared=True)
    return nullcontext()
