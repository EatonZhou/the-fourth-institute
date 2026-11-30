"""Per-artifact leases let long cache builders coexist with expiry scans."""
from contextlib import contextmanager
from hashlib import sha256

from .directory.paths import FIXED_ARTIFACT_SCOPES, cleanup_location, lexical_path
from .lifetime_execution_lease import execution_lease
from .portal.database import portal_database


def retention_coordination_database():
    """Permanent protocol identity, independent of the artifact table layout.

    Old workers use this namespace for both PG and filesystem execution leases.
    Changing it during a table move would admit concurrent builders/eviction.
    """
    return portal_database(schema='directory_retention')


@contextmanager
def cache_lease(path, *, blocking=True, shared=False):
    database = retention_coordination_database()
    location = cleanup_location(path.absolute())
    # Preserve lock identity across the representation cutover. This is a
    # process coordination key, not a stored artifact location.
    if location.partition(':')[0] in FIXED_ARTIFACT_SCOPES:
        location = lexical_path(path.absolute()).as_posix()
    identity = database.schema + ':cache:' + location
    key = int.from_bytes(sha256(identity.encode()).digest()[:8], 'big', signed=True)
    # Keep PG ordering, but only the actual execution lease proves that a
    # filesystem user ended. Losing this session must not admit eviction.
    with database.advisory_lock(key, blocking=blocking, shared=shared) as acquired:
        if not acquired:
            yield False
            return
        with execution_lease(identity, namespace=database.schema,
                             blocking=blocking, shared=shared) as running:
            yield running
