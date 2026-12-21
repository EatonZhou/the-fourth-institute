"""Workspace identity, location and lifecycle. No Resident or descriptor copies.

Callers may supply their transaction so identity, ownership and bindings commit
together. Resource descriptors are disposable projections of these typed rows.
"""
from __future__ import annotations

from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from management_common.state import deletions
from management_common.text_values import stripped_text
from management_common.clock import utc_now_offset_micros as now
from management_common.portal.database import portal_database, _database_schema, portal_database_url
from management_common.resource.identity import get_resource_type_registry
from management_common.database.time import decode_times
from management_common.instance.locations import located_path, stored_location
from management_common.instance.manifest import AREAS, current_instance
from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.paths import DirectoryComparison, lexical_path, stored_location_filter

from ..errors import ResourceVersionConflict


# A location is an area reference (``projects:AI/agents/...``) or a host
# directory's absolute path. Accept native Windows separators as well as the
# forward slashes used by installation exports. A drive or UNC share root is
# not a workspace.
LOCATION_CHECK = (
    "replace(path, chr(92), '/') ~ '^(/[^/].*|[A-Za-z]:/.+|//[^/]+/[^/]+/.+|("
    + "|".join(AREAS) + "):([^/].*)?)$'"
)


def canonical_path(value: object) -> str:
    raw = stripped_text(value)
    if not raw or not Path(raw).expanduser().is_absolute():
        raise ValueError("Workspace path must be absolute")
    resolved = Path(raw).expanduser().resolve(strict=False)
    if resolved.parent == resolved:
        raise ValueError("Workspace cannot use the filesystem root")
    # Match paths materialized from release SQL and the '/' prefix queries.
    return resolved.as_posix()


def _located(row):
    return {**row, "path": located_path(row["path"])}


def registrant_fields(actor: object) -> tuple[str, str]:
    """Who registered a Workspace: the User or Resident ``actor`` names, and the owner a personal AMA's Resident stands for.

    Portal services and scripts are not registrants: a Workspace Portal creates
    for a Resident, Lineage or Project gives no one @full by being created.
    """
    from management_portal.permission_system.facts import principal_id

    import re

    creator = principal_id(actor)
    # A resource ID other than a Resident's (a Lineage running a handoff) names
    # no person, though it parses as a user name; it would give its members @full.
    if not creator or (re.fullmatch(r"[a-z]+_[0-9a-f]{12}", creator) and not creator.startswith("resident_")):
        return "", ""
    owner = ""
    if creator.startswith("resident_"):
        from management_portal.permission_system.personal_ama import owner_of
        owner = owner_of(creator) or ""
    return creator, owner if owner != creator else ""


def refresh_directory_dependency(connection, workspace_id, *, registration_paths=None):
    from management_common.directory import dependencies as deps
    if not deps.installed(connection):
        return
    table = '"' + _database_schema('workspace') + '".workspaces'
    row = connection.execute(f'SELECT path,owner_id FROM {table} WHERE workspace_id=%s', (workspace_id,)).fetchone()
    entries = [] if row is None else [('', row['owner_id'], located_path(row['path']), 'owned')]
    deps.replace(connection, 'workspace', workspace_id, entries, registration_paths=registration_paths)


def rename_project(connection, old_id, new_id, *, apply):
    """Keep ownership, modification time and directory dependencies atomic."""
    table = '"' + _database_schema('workspace') + '".workspaces'
    if not connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]:
        return {}
    if apply:
        rows = connection.execute(
            f"UPDATE {table} SET owner_id=%s, updated_at=clock_timestamp() "
            "WHERE owner_id=%s RETURNING workspace_id", (new_id, old_id)).fetchall()
        for row in rows:
            refresh_directory_dependency(connection, row['workspace_id'])
        count = len(rows)
    else:
        count = connection.execute(f"SELECT count(*) FROM {table} WHERE owner_id=%s", (old_id,)).fetchone()[0]
    return {"workspace.workspaces": count} if count else {}


def initialize_directory_owner(connection):
    store = WorkspaceStore.__new__(WorkspaceStore)
    store.database = portal_database(schema='workspace')
    store.table = '"' + store.database.schema + '".workspaces'
    connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{store.database.schema}"')
    store._initialize(connection)


class WorkspaceStore:
    def __init__(self):
        self.database = portal_database(schema="workspace")
        from management_common.state.notifications import GenerationCache
        self._descriptors = GenerationCache()
        self.table = f'"{self.database.schema}".workspaces'
        self.cleanup = get_directory_cleanup_store()

    def install(self):
        with self.database.install_schema() as connection:
            self._initialize(connection)
            from ..state_inventory import WORKSPACE_HINT, install_hint
            install_hint(connection, WORKSPACE_HINT)

    def _record_registrant(self, connection, workspace_id, actor) -> bool:
        creator, created_for = registrant_fields(actor)
        if not creator:
            return False
        return connection.execute(
            f"UPDATE {self.table} SET created_by=%s,created_for=%s WHERE workspace_id=%s AND created_by IS NULL",
            (creator,created_for,workspace_id)).rowcount == 1

    def _initialize(self, connection):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           (self.table + ":init",))
        if connection.execute("SELECT to_regclass(%s)", (self.table,)).fetchone()[0] is not None:
            return
        connection.execute(f"""CREATE TABLE {self.table} (
            workspace_id TEXT PRIMARY KEY CHECK (workspace_id ~ '^workspace_[0-9a-f]{{12}}$'),
            path TEXT NOT NULL CONSTRAINT workspaces_location_check CHECK ({LOCATION_CHECK}),
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            owner_id TEXT NOT NULL CHECK (owner_id <> ''),
            operation_id TEXT UNIQUE,
            created_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL,
            created_by TEXT,created_for TEXT
        )""")
        connection.execute(f"CREATE UNIQUE INDEX workspaces_live_path_idx "
                           f"ON {self.table}(path)")
        from management_common.directory.dependencies import guard_new_table
        guard_new_table(connection, table=self.table, kind='workspace', key='workspace_id',
                        watched=['path','owner_id'])

    def rows(self, ids: Iterable[str], *, connection=None, include_deleted=False):
        ids = list(dict.fromkeys(ids))
        if not ids:
            return {}
        read = self.database.snapshot if include_deleted else self.database.read
        with nullcontext(connection) if connection is not None else read() as conn:
            rows = conn.execute(f"SELECT * FROM {self.table} WHERE workspace_id = ANY(%s)", (ids,)).fetchall()
            found = {row["workspace_id"]: _located(decode_times(row, ("created_at", "updated_at"))) for row in rows}
            missing = set(ids) - found.keys()
            if include_deleted and missing:
                markers = conn.execute(f"SELECT * FROM {deletions.table()} "
                                       "WHERE kind='workspace' AND resource_id=ANY(%s)", (sorted(missing),))
                found.update((row["resource_id"], decode_times(row, ("deleted_at",))) for row in markers.fetchall())
            return found

    def live_owner_location(self, workspace_id, *, connection):
        """Stored location used to match an unpublished domain allocation in the caller's snapshot."""
        return connection.execute(
            f"SELECT owner_id,path FROM {self.table} WHERE workspace_id=%s",
            (workspace_id,),
        ).fetchone()

    def fence_binding_snapshots(self, workspace_ids, *, connection):
        """Version the affected rows in the transaction that first reserves a move.

        Fixed-snapshot binding writers take FOR SHARE on these rows. PostgreSQL
        retries stale writers without requiring a global epoch or rejecting
        unrelated bindings. The business fields and updated_at stay unchanged.
        """
        connection.execute(f"UPDATE {self.table} SET title=title WHERE workspace_id=ANY(%s)", (workspace_ids,))

    def lock_for_retirement(self, workspace_id, *, connection):
        """Fence location changes and new FK references until the retirement decision commits."""
        self.cleanup.lock(connection)
        connection.execute(
            f"SELECT workspace_id FROM {self.table} WHERE workspace_id=%s FOR UPDATE",
            (workspace_id,),
        ).fetchone()
        return self.rows([workspace_id], connection=connection)[workspace_id]

    def paths(self, ids, *, connection=None):
        ids = list(dict.fromkeys(ids))
        rows = self.rows(ids, connection=connection)
        missing = set(ids) - rows.keys()
        if missing:
            raise KeyError("Missing or deleted Workspace: " + ", ".join(sorted(missing)))
        return {wid: row["path"] for wid, row in rows.items()}

    def ensure(self, workspace_id: str, path: str, *, title="", connection=None, move=False,
               owner_id=None, operation_id=None, child_of_operation=False, registrant=""):
        get_resource_type_registry().validate(workspace_id, "workspace")
        absolute = canonical_path(path)
        path = stored_location(absolute)
        def write(conn):
            # An existing, unchanged registration is an observation, not a
            # path allocation. A concurrent deletion may follow this read;
            # this branch never writes and cannot revive it.
            observed = conn.execute(f"SELECT path FROM {self.table} WHERE workspace_id=%s",
                                    (workspace_id,)).fetchone()
            if observed:
                if observed['path'] == path:
                    return workspace_id
            self.cleanup.lock(conn)
            from management_common.directory.dependencies import prepare_write
            prepare_write(conn)
            # The partial path index arbitrates concurrent registration, while
            # the row lock prevents a stale save from reviving a deletion.
            row = conn.execute(f"SELECT * FROM {self.table} WHERE workspace_id=%s FOR UPDATE",
                               (workspace_id,)).fetchone()
            if row:
                if row["path"] != path:
                    self._require_distinct_location(conn, absolute, workspace_id)
                    self.cleanup.assert_available(absolute, connection=conn, operation_id=operation_id)
                    if not move:
                        raise ValueError("Workspace path differs from its registered location")
                    conn.execute(f"UPDATE {self.table} SET path=%s,"
                                 "updated_at=GREATEST(%s::timestamptz, updated_at + interval '1 microsecond') "
                                 "WHERE workspace_id=%s",
                                 (path, now(), workspace_id))
                    self.refresh_directory_dependency(workspace_id, connection=conn)
                return workspace_id
            self._require_distinct_location(conn, absolute, workspace_id)
            self._insert(conn, workspace_id, absolute, path, title=title,
                         owner_id=owner_id, operation_id=operation_id, child_of_operation=child_of_operation,
                         registrant=registrant)
            return workspace_id
        return write(connection) if connection is not None else self.database.write(write)

    def _insert(self, connection, workspace_id, absolute, stored, *, title="", owner_id=None,
                operation_id=None, child_of_operation=False, registrant="", registration_paths=None):
        """Insert after the caller's locked identity and location decision."""
        from ..deleted_identity_boundary import require_live_identity
        require_live_identity(connection, workspace_id)
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)
        self.cleanup.assert_available(absolute, connection=connection, operation_id=operation_id,
                                      registration_paths=registration_paths)
        timestamp = now()
        connection.execute(f"INSERT INTO {self.table} "
                           "(workspace_id,path,title,owner_id,operation_id,created_at,updated_at) "
                           "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                           (workspace_id, stored, title or Path(absolute).name,
                            owner_id or workspace_id, None if child_of_operation else operation_id, timestamp, timestamp))
        # The real actor that asked for this registration; Portal's own registrations pass none.
        registered = self._record_registrant(connection, workspace_id, registrant)
        refresh_directory_dependency(connection, workspace_id, registration_paths=registration_paths)
        if registered:
            # The Workspace and its registrant's @full enter the permission
            # instance with the registration (relation rule "Workspace 登记人").
            # Portal-made Workspaces keep their place through their owner.
            from management_portal import permission_system
            descriptor = self.descriptor(self.rows([workspace_id], connection=connection)[workspace_id])
            permission_system.sync_resource(descriptor, resource_type="workspace", connection=connection)

    def _location(self, connection, absolute, *, exclude=None):
        # Equal native keys must also agree after folding every component.
        # Reject unrelated paths without probing their parent directories.
        # Only the native comparison can establish equality.
        comparison = DirectoryComparison()
        target = Path(absolute)
        key = comparison.location_key(target)
        folded = tuple(part.casefold() for part in key)
        predicate, params = stored_location_filter([target], current_instance(), comparison)
        rows = connection.execute(f'SELECT workspace_id,location AS path FROM '
                                  f'(SELECT workspace_id,path AS location FROM {self.table}) w '
                                  f'WHERE {predicate}', params).fetchall()
        for row in rows:
            if row['workspace_id'] == exclude:
                continue
            candidate = lexical_path(located_path(row['path']))
            if tuple(part.casefold() for part in candidate.parts) == folded and comparison.location_key(candidate) == key:
                return row
        return None

    def _require_distinct_location(self, connection, path, workspace_id):
        row = self._location(connection, path, exclude=workspace_id)
        if row is not None:
            raise ValueError('Workspace location already has a different identity: ' + row['workspace_id'])

    def require_owner(self, workspace_id, *, expected_version, expected_owner,
                              expected_path, connection):
        """Validate a relocation snapshot under the identity owner's row lock."""
        row = connection.execute(f'SELECT * FROM {self.table} WHERE workspace_id=%s FOR UPDATE',
                                 (workspace_id,)).fetchone()
        if row is None:
            raise KeyError(workspace_id)
        row = _located(decode_times(row, ('created_at', 'updated_at')))
        if (row['updated_at'] != expected_version or row['owner_id'] != expected_owner
                or row['path'] != str(expected_path)):
            raise ResourceVersionConflict('Workspace relocation snapshot changed',
                expected_version=expected_version, current_version=row['updated_at'])
        return row

    def restore_owner(self, workspace_id, *, owner_id, expected_version, expected_owner,
                      expected_path, connection):
        """Apply the lifecycle owner's declaration against a locked snapshot."""
        if not owner_id:
            raise ValueError('Workspace directory owner is required')
        self.cleanup.lock(connection)
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)
        self.require_owner(workspace_id, expected_version=expected_version,
            expected_owner=expected_owner, expected_path=expected_path, connection=connection)
        connection.execute(f'UPDATE {self.table} SET owner_id=%s,'
                           "updated_at=GREATEST(clock_timestamp(),updated_at+interval '1 microsecond') "
                           'WHERE workspace_id=%s', (owner_id, workspace_id))
        self.refresh_directory_dependency(workspace_id, connection=connection)
        from management_portal import permission_system
        current = self.rows([workspace_id], connection=connection)[workspace_id]
        permission_system.sync_resource(self.descriptor(current), resource_type="workspace", connection=connection)

    def refresh_directory_dependency(self, workspace_id, *, connection):
        refresh_directory_dependency(connection, workspace_id)

    def update_metadata(self, workspace_id: str, *, title=None, summary=None, expected_version: str, authorize):
        """Compare and change metadata while holding the lifecycle row lock.

        The resource provider authorizes the locked row, so a concurrent move
        cannot change its personal-AMA boundary between the check and write.
        """
        get_resource_type_registry().validate(workspace_id, "workspace")
        if title is None and summary is None:
            raise ValueError("Workspace update requires title or summary")
        if title is not None and (not isinstance(title, str) or not title.strip() or "\x00" in title):
            raise ValueError("Workspace title must be a nonempty string without NUL")
        if summary is not None and (not isinstance(summary, str) or "\x00" in summary or len(summary) > 2000):
            raise ValueError("Workspace summary must be text of at most 2000 characters without NUL")
        if not isinstance(expected_version, str) or not expected_version.strip():
            raise ValueError("Workspace expected_version must be a nonempty string")

        def write(conn):
            row = conn.execute(f"SELECT * FROM {self.table} WHERE workspace_id=%s FOR UPDATE",
                               (workspace_id,)).fetchone()
            if row is None:
                raise KeyError(workspace_id)
            current = decode_times(row, ('created_at', 'updated_at'))
            authorize(self.descriptor(current))
            if expected_version != current["updated_at"]:
                raise ResourceVersionConflict(
                    "Workspace changed since it was read",
                    expected_version=expected_version, current_version=current["updated_at"],
                )
            next_title = title.strip() if title is not None else row["title"]
            next_summary = summary.strip() if summary is not None else row["summary"]
            if next_title == row["title"] and next_summary == row["summary"]:
                return self.descriptor(current)
            row = conn.execute(
                f"UPDATE {self.table} SET title=%s,summary=%s,"
                "updated_at=GREATEST(%s::timestamptz, updated_at + interval '1 microsecond') "
                "WHERE workspace_id=%s RETURNING *",
                (next_title, next_summary, now(), workspace_id),
            ).fetchone()
            return self.descriptor(decode_times(row, ('created_at', 'updated_at')))

        return self.database.write(write)

    def rename(self, workspace_id: str, title: str, *, expected_version: str, authorize):
        return self.update_metadata(workspace_id, title=title, expected_version=expected_version, authorize=authorize)

    def owned_binding(self, owner_id, path, *, connection):
        row = connection.execute(
            f"SELECT workspace_id FROM {self.table} WHERE path=%s AND owner_id=%s",
            (stored_location(canonical_path(path)), owner_id),
        ).fetchone()
        if row:
            return {"workspace_id": row["workspace_id"], "path": canonical_path(path), "purpose": ""}
        return None

    def for_path(self, path: str, *, new_id, preferred_id="", registrant="") -> str:
        absolute = canonical_path(path)
        stored = stored_location(absolute)
        def identity(row):
            if preferred_id and row['workspace_id'] != preferred_id:
                raise ValueError("Workspace path already has a different identity")
            return row['workspace_id']

        # Observation only: the partial unique index supplies the live exact
        # spelling. Like ensure's unchanged read, this may become stale after
        # the statement and cannot reserve a path for a later mutation.
        with self.database.read() as conn:
            row = conn.execute(f"SELECT workspace_id FROM {self.table} "
                               "WHERE path=%s", (stored,)).fetchone()
        if row:
            return identity(row)

        # Only a standalone registration knows its whole write set up front.
        # Keep the exclusive gate for an enclosing owner that may move/retire.
        standalone = self.database._current_connection() is None

        def write(conn):
            locks = None
            if standalone:
                locks = self.cleanup.lock_registration_paths(conn, [absolute])
            else:
                self.cleanup.lock(conn)
            row = self._location(conn, absolute)
            if row:
                return identity(row)
            if not Path(absolute).is_dir():
                raise ValueError('Workspace registration requires an existing directory')
            workspace_id = preferred_id or new_id()
            get_resource_type_registry().validate(workspace_id, "workspace")
            # Distinct paths can now reach a supplied identity concurrently.
            # Order the missing-row check as well as the insert for that ID.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                         (self.table + ':identity:' + workspace_id,))
            # The location decision above already covered all live identities.
            # Check whether the supplied ID already points to another location.
            existing = conn.execute(f"SELECT path FROM {self.table} "
                                    "WHERE workspace_id=%s FOR UPDATE", (workspace_id,)).fetchone()
            if existing:
                raise ValueError("Workspace path differs from its registered location")
            self._insert(conn, workspace_id, absolute, stored, registrant=registrant, registration_paths=locks)
            return workspace_id
        return self.database.write(write)

    def mark_deleted(self, workspace_id, *, deleted_at, deleted_by, connection):
        from management_common.directory.dependencies import prepare_write
        self.cleanup.lock(connection)
        prepare_write(connection)
        from ..directory.deletion_receipts import record_removal
        row=connection.execute(f"DELETE FROM {self.table} WHERE workspace_id=%s RETURNING owner_id,title",
                               (workspace_id,)).fetchone()
        if row:
            record_removal(connection,"workspace",workspace_id,actor=deleted_by,title=row["title"],
                           owner_id=row["owner_id"],deleted_at=deleted_at)
        self.refresh_directory_dependency(workspace_id, connection=connection)

    @staticmethod
    def descriptor(row):
        return {
            "schema": "tfi.collaboration-descriptor",
            "resource_id": row["workspace_id"], "title": row["title"], "summary": row["summary"],
            "attributes": {"path": located_path(row["path"]),
                           "directory": {"owner_id": row['owner_id']},
                           # The registrant (relation 创建者); Portal-created Workspaces have none.
                           **({"created_by": row["created_by"]} if row.get("created_by") else {}),
                           **({"created_for": row["created_for"]} if row.get("created_for") else {})},
            "relations": [], "project_ids": [],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def descriptors(self, ids=None, *, connection=None):
        from copy import deepcopy
        from management_common.state.notifications import generations

        ids = None if ids is None else tuple(dict.fromkeys(ids))
        # A direct or batched identity lookup must observe a committed retirement
        # even before this process receives the Workspace change notification.
        if ids is not None or connection is not None or self.database._current_connection() is not None:
            return self._read_descriptors(ids, connection)
        keys = (f"{self.database.schema}:workspace:*",)
        return deepcopy(self._descriptors.read(ids, keys, lambda: self._read_descriptors(ids, None),
                                               clock=generations(self.database.dsn)))

    def _read_descriptors(self, ids, connection):
        if ids is None:
            with nullcontext(connection) if connection is not None else self.database.read() as conn:
                rows = conn.execute(f"SELECT w.* FROM {self.table} w "
                                    "ORDER BY w.workspace_id").fetchall()
            return {row["workspace_id"]: self.descriptor(decode_times(row, ('created_at', 'updated_at')))
                    for row in rows}
        return {wid: self.descriptor(row) for wid, row in
                self.rows(ids, connection=connection).items()}


@lru_cache(maxsize=16)
def _store(dsn, schema):
    return WorkspaceStore()


def get_workspace_store():
    return _store(portal_database_url(), _database_schema("workspace"))
