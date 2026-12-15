"""Read and lock directory claims without installing or mutating their owners."""
from contextlib import nullcontext

from ..portal.database import portal_database
from ..tasks.kinds import SERVICES, cleanup_kind
from ..tasks.schema import ACTIVE, task_table
from . import dependency_index
from .paths import DirectoryComparison, lexical_path, cleanup_path


DIRECTORY_KINDS = {component: cleanup_kind(service, directory=True) for service, component in SERVICES.items()}
KINDS = tuple(DIRECTORY_KINDS.values())
_KIND_SQL = ','.join(repr(kind) for kind in KINDS)


class DirectoryPendingCleanup(FileExistsError):
    def __init__(self, cleanup_id: str):
        self.cleanup_id = cleanup_id
        super().__init__('Directory is reserved for pending cleanup: ' + cleanup_id)


class DirectoryClaims:
    def __init__(self):
        self.database = portal_database(schema='directory_lifecycle')
        self.lock_namespace = f'"{self.database.schema}".cleanup'
        self.tasks = task_table()
        # A relational projection lets existing directory observations keep
        # their semantics and lets PostgreSQL push subject and state predicates down.
        self.rows = f"""(SELECT task_id AS cleanup_id,subject AS owner_id,actor,
            payload->>'operation_id' AS operation_id,payload->>'location' AS location,
            payload->'preserved_locations' AS preserved_locations,created_at,next_attempt_at AS available_at,
            CASE WHEN state='succeeded' THEN ended_at END AS completed_at,
            attempts,last_error,state,kind FROM {self.tasks} WHERE kind IN ({_KIND_SQL})) AS cleanup"""
        self.reservations = f'"{self.database.schema}".path_reservations'

    def lock(self, connection, *, shared=False):
        # Serialize short path decisions, never the physical filesystem walk.
        # Shared users must also order their own conflict set (path/owner)
        # and may not expand it or upgrade this gate within the transaction.
        function = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
        connection.execute(f'SELECT {function}(hashtextextended(%s,0))',
                           (self.lock_namespace + ':paths',))

    def pending_at(self, path, *, connection=None, include_descendants=True):
        target = lexical_path(path)
        with nullcontext(connection) if connection is not None else self.database.read() as conn:
            if dependency_index.available(conn):
                candidates = dependency_index.overlaps(conn, target, comparison=DirectoryComparison(), kinds=['cleanup'])
                rows = conn.execute(f'SELECT cleanup_id,location FROM {self.rows} '
                    f"WHERE state IN {ACTIVE} AND cleanup_id=ANY(%s::text[])",
                    ([row['object_id'] for row in candidates],)).fetchall()
            else:
                rows = conn.execute(f'SELECT cleanup_id,location FROM {self.rows} '
                                    f"WHERE state IN {ACTIVE} ORDER BY created_at,cleanup_id").fetchall()
        comparison = DirectoryComparison()
        return [row['cleanup_id'] for row in rows
                if (comparison.overlaps(target, cleanup_path(row['location'])) if include_descendants
                    else comparison.contains(cleanup_path(row['location']), target))]
