"""Registry documents owned by ResourceService, stored in PostgreSQL.

Portal keeps everything it depends on in the database
(decision_86aed2f0e8c7). Every document belongs to a collection
(``resident``, ``repo`` ...) and carries the collection revision at
which it was last written, so caches refresh by reading only what changed.
Dev and Release share one registry.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any

from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_common.portal.database import portal_database

from .registry_directory_records import COLLECTIONS, GUARD_CONDITION
from . import content_directories, repo_store, discovery_store, tombstone_store, live_source_store, projection_release_store, registration_control_store, lifecycle_record_store

SCHEMA = "resource_registry"
SCHEMA_VERSION = "tfi.resource-registry.v2"

_DDL = (
    "CREATE TABLE registry_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # Revisions come from one sequence so a rolled-back write never hands its
    # revision to a later commit; caches keyed by revision stay correct.
    "CREATE SEQUENCE registry_revision_seq",
    "CREATE TABLE registry_collections (collection TEXT PRIMARY KEY, revision BIGINT NOT NULL)",
    """
    CREATE TABLE registry_documents (
        collection TEXT NOT NULL,
        document_id TEXT NOT NULL,
        revision BIGINT NOT NULL,
        document_json JSONB NOT NULL,
        PRIMARY KEY (collection, document_id)
    )
    """,
    "CREATE INDEX registry_documents_revision_idx ON registry_documents(collection, revision)",
    "CREATE TABLE deleted_identities (resource_id TEXT PRIMARY KEY)",
)


def _encode(document: Mapping[str, Any]) -> str:
    return json_text(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


_COLLECTION_TABLES = {
    **dict.fromkeys(content_directories.KINDS, content_directories.TABLE),
    'repo': repo_store.TABLE,
    **dict.fromkeys(discovery_store.KINDS, discovery_store.TABLE),
    **dict.fromkeys(tombstone_store.KINDS, tombstone_store.TABLE),
    **dict.fromkeys(live_source_store.KINDS, live_source_store.TABLE),
    **dict.fromkeys(projection_release_store.KINDS, projection_release_store.TABLE),
    **dict.fromkeys(registration_control_store.KINDS, registration_control_store.TABLE),
    **lifecycle_record_store.TABLES,
}


def feature_registry_owners():
    """Finite declarations from business owners sharing this transaction host."""
    from management_common.feature_contributions import contributions
    import re
    owners=contributions('resource.registry_owner')
    claimed=set(_COLLECTION_TABLES)
    tables=set(_COLLECTION_TABLES.values())
    for feature,owner in owners:
        for kind,table in owner['tables'].items():
            if kind in claimed or table in tables or not re.fullmatch('[a-z_][a-z0-9_]*',table):
                raise ValueError('Conflicting registry owner declaration: '+feature)
            claimed.add(kind);tables.add(table)
    return owners


def collection_tables():
    return {**_COLLECTION_TABLES, **{kind:table for _,owner in feature_registry_owners()
        for kind,table in owner['tables'].items()}}


def collection_table(collection):
    return collection_tables().get(collection, "registry_documents")


def collection_groups(collections):
    """Group query parameters by trusted owner table, including unclaimed kinds."""
    tables = collection_tables()
    groups = {}
    for collection in dict.fromkeys(collections):
        groups.setdefault(tables.get(collection, "registry_documents"), []).append(collection)
    return groups.items()


def initialize_current_owner_tables(connection, schema):
    """Compose the read projection once; individual owners never replace it."""
    content_directories.initialize(connection, schema)
    repo_store.initialize(connection, schema)
    discovery_store.initialize(connection, schema)
    tombstone_store.initialize(connection, schema)
    live_source_store.initialize(connection, schema)
    projection_release_store.initialize(connection, schema)
    registration_control_store.initialize(connection, schema)
    lifecycle_record_store.initialize(connection, schema)
    for _,owner in feature_registry_owners():
        owner['initialize'](connection,schema)
    from psycopg import sql
    tables=collection_tables()
    base=sql.SQL('SELECT collection,document_id,revision,document_json FROM {}.registry_documents WHERE collection NOT IN ({})').format(
        sql.Identifier(schema),sql.SQL(',').join(map(sql.Literal,tables)))
    parts=[base]+[sql.SQL('SELECT collection,document_id,revision,document_json FROM {}.{}').format(
        sql.Identifier(schema),sql.Identifier(table)) for table in dict.fromkeys(tables.values())]
    connection.execute(sql.SQL('CREATE OR REPLACE VIEW {}.current_resource_documents AS ').format(sql.Identifier(schema)) + sql.SQL(' UNION ALL ').join(parts))


def initialize_directory_owner(connection):
    """Create an absent registry in the installer's external transaction."""
    schema = portal_database(schema=SCHEMA).schema
    if connection.execute('SELECT to_regclass(%s)', ('"' + schema + '".registry_documents',)).fetchone()[0]:
        return
    previous = connection.execute('SHOW search_path').fetchone()[0]
    connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    connection.execute("SELECT set_config('search_path',%s,true)", ('"' + schema + '"',))
    try:
        for statement in _DDL:
            connection.execute(statement)
        connection.execute('INSERT INTO registry_meta(key,value) VALUES (%s,%s)', ('schema', SCHEMA_VERSION))
        initialize_current_owner_tables(connection, schema)
    finally:
        connection.execute("SELECT set_config('search_path',%s,true)", (previous,))


class RegistryWriter:
    """Changes made inside one registry transaction."""

    def __init__(self, connection: Any, collections: tuple[str, ...], schema: str, registration_paths=None) -> None:
        self.registration_paths = registration_paths
        self._connection = connection
        self._schema = f'"{schema}"'
        self._schema_name = schema
        self._collections = collections
        self._changed: set[str] = set()
        self._revisions: dict[str, int] = {}
        self._unchanged_revisions: dict[str, int] = {}
        self._previous: dict[str, int] = {}
        # True once the writer's own transaction committed; a writer nested in
        # an enclosing transaction leaves the commit (or rollback) to it.
        self.committed = False

    @property
    def connection(self) -> Any:
        """The open transaction the changes are written in, for records that must commit with them."""
        return self._connection

    def _check(self, collection: str) -> None:
        if collection not in self._collections:
            raise ValueError(f"registry collection {collection!r} is not locked by this transaction")

    def get(self, collection: str, document_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            f"SELECT document_json FROM {self._schema}.{collection_table(collection)} WHERE collection=%s AND document_id=%s",
            (collection, document_id),
        ).fetchone()
        return None if row is None else located_record(row["document_json"])

    def get_many(self, collection: str, document_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = sorted({str(value) for value in document_ids if str(value)})
        if not ids:
            return {}
        rows = self._connection.execute(
            f"SELECT document_id, document_json FROM {self._schema}.{collection_table(collection)} "
            "WHERE collection=%s AND document_id = ANY(%s)",
            (collection, ids),
        ).fetchall()
        return {str(row["document_id"]): located_record(row["document_json"]) for row in rows}

    def documents(self, collection: str) -> dict[str, dict[str, Any]]:
        """Every document of a collection, read under this transaction's lock."""
        rows = self._connection.execute(
            f"SELECT document_id, document_json FROM {self._schema}.{collection_table(collection)} WHERE collection=%s ORDER BY document_id",
            (collection,),
        ).fetchall()
        return {str(row["document_id"]): located_record(row["document_json"]) for row in rows}

    def _next_revision(self, collection: str) -> int:
        if collection not in self._revisions:
            previous = self._connection.execute(
                f"SELECT revision FROM {self._schema}.registry_collections WHERE collection=%s", (collection,),
            ).fetchone()
            self._previous[collection] = int(previous["revision"]) if previous else 0
            row = self._connection.execute(
                f"INSERT INTO {self._schema}.registry_collections(collection, revision) "
                f"VALUES (%s, nextval('{self._schema}.registry_revision_seq')) "
                "ON CONFLICT(collection) DO UPDATE SET revision=excluded.revision "
                "RETURNING revision",
                (collection,),
            ).fetchone()
            self._revisions[collection] = int(row["revision"])
        return self._revisions[collection]

    def put(self, collection: str, document_id: str, document: Mapping[str, Any]) -> None:
        """Persist a changed JSON value; repeated values leave revisions intact."""
        self._check(collection)
        if self.registration_paths is not None:
            from management_common.directory.paths import cleanup_path
            from .registry_directory_records import locations
            # The source guard replaces the old directory dependency rows on
            # UPDATE. Cover both versions before touching that source row.
            previous = self.get(collection, document_id) or {}
            for version in (previous, document):
                for entry in locations(collection, version):
                    self.registration_paths.require(self._connection, cleanup_path(entry['path']))
        if collection in COLLECTIONS:
            from management_common.directory.dependencies import prepare_write
            prepare_write(self._connection)
        from .deleted_identity_boundary import check_registry_write
        check_registry_write(self._connection, self._schema_name, collection, str(document_id), document)
        if collection in content_directories.KINDS:
            content_directories.validate(document, collection=collection)
        elif collection == 'repo':
            repo_store.validate(document)
        elif collection in discovery_store.KINDS:
            discovery_store.validate(document)
        elif collection in tombstone_store.KINDS:
            tombstone_store.validate(document)
        elif collection in lifecycle_record_store.KINDS:
            lifecycle_record_store.validate(document)
        elif collection in registration_control_store.KINDS:
            registration_control_store.validate(document)
        elif collection in projection_release_store.KINDS:
            projection_release_store.validate(document)
        elif collection in live_source_store.KINDS:
            live_source_store.validate(document)
        for _,owner in feature_registry_owners():
            if collection in owner['tables']:
                owner['validate'](document)
        encoded = _encode(document)
        # The writer holds the collection lock, including for absent rows.
        # Compare persisted JSONB semantics (not Python's True == 1) before
        # allocating a revision or touching the directory dependency mirror.
        table = collection_table(collection)
        unchanged = self._connection.execute(
            f"SELECT c.revision FROM {self._schema}.{table} d "
            f"JOIN {self._schema}.registry_collections c USING (collection) "
            "WHERE collection=%s AND document_id=%s AND document_json=%s::jsonb",
            (collection, str(document_id), encoded),
        ).fetchone()
        if unchanged is not None:
            # Callers consume revisions after every accepted put. Keep this
            # separate so a later changed put still allocates a fresh revision.
            self._unchanged_revisions[collection] = int(unchanged["revision"])
            return
        revision = self._next_revision(collection)
        self._connection.execute(
            f"INSERT INTO {self._schema}.{table}(collection, document_id, revision, document_json) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT(collection, document_id) DO UPDATE "
            "SET revision=excluded.revision, document_json=excluded.document_json",
            (collection, str(document_id), revision, encoded),
        )
        self._changed.add(collection)

        from .registry_directory_records import refresh_directory_dependency
        refresh_directory_dependency(self._connection, collection, str(document_id), document,
                                     registration_paths=self.registration_paths)

    def restore_article(self, article_id, document, audit):
        """Atomic owner switch. Call only from the verified Article recovery domain.

        The durable recovery audit retains the deletion evidence; no generic
        creation API exposes this transition or accepts an allow-deleted flag.
        """
        self._check('article')
        self._check('article_restorations')
        if (document.get('id') != article_id or audit.get('resource_id') != article_id
                or audit.get('mode') != 'partial_restore' or not audit.get('manuscript_cleanup')):
            raise ValueError('Invalid internal Article restoration record')
        row = self._connection.execute(f'SELECT resource_id FROM {self._schema}.deleted_identities '
            'WHERE resource_id=%s FOR UPDATE', (article_id,)).fetchone()
        if not row or self.get('article', article_id) is not None:
            raise ValueError('Article identity changed before restoration')
        # These writes and the permission/retention owner writes enlist in one
        # transaction. Ordinary creation never observes a cleared tombstone.
        self.put('article_restorations', article_id, audit)
        self.put('article', article_id, document)
        self._connection.execute(f'DELETE FROM {self._schema}.deleted_identities WHERE resource_id=%s', (article_id,))

    def delete(self, collection: str, document_id: str) -> bool:
        self._check(collection)
        if self.registration_paths is not None:
            raise ValueError('Scoped registration cannot remove directory records')
        deleted = self._connection.execute(
            f"DELETE FROM {self._schema}.{collection_table(collection)} WHERE collection=%s AND document_id=%s",
            (collection, str(document_id)),
        ).rowcount
        if deleted:
            self._next_revision(collection)
            self._changed.add(collection)
            from .registry_directory_records import refresh_directory_dependency
            refresh_directory_dependency(self._connection, collection, str(document_id), None)
        return bool(deleted)

    @property
    def revisions(self) -> dict[str, int]:
        """Collection revisions after accepted writes, including unchanged puts."""
        return {**self._unchanged_revisions, **self._revisions}

    def advances(self, collection: str, cached_revision: int) -> int | None:
        """The revision a cache at ``cached_revision`` may move to after this
        committed write, or ``None`` when the cache must refresh instead."""
        if not self.committed or collection not in self._revisions:
            return None
        if self._previous.get(collection) != cached_revision:
            return None
        return self._revisions[collection]


class RegistryStore:
    """One PostgreSQL schema of registry documents shared by every Portal process."""

    def __init__(self) -> None:
        self.database = portal_database(schema=SCHEMA)
        self._ready = False
        self._lock = threading.Lock()

    def inspect_article_identity(self, collection: str, resource_id: str) -> dict:
        """Read one Article's tombstone and live registration in one snapshot.

        Missing owner storage is evidence missing, never an empty initialized
        registry. No schema bootstrap, revisions or complete collection reads.
        """
        import re
        if collection != 'article' or not re.fullmatch(r'article_[0-9a-f]{12}', resource_id):
            raise ValueError('Article inspection requires the exact article collection and ID')
        schema = f'"{self.database.schema}"'
        with self.database.snapshot() as connection:
            owner = collection_table(collection)
            missing = [table for table in (owner, 'deleted_identities')
                       if connection.execute('SELECT to_regclass(%s)', (schema + '.' + table,)).fetchone()[0] is None]
            if missing:
                return {'status': 'indeterminate', 'reason': 'table_not_found', 'missing': missing}
            live = connection.execute(f'SELECT revision FROM {schema}.{owner} '
                'WHERE collection=%s AND document_id=%s', (collection, resource_id)).fetchone()
            deleted = connection.execute(f'SELECT 1 FROM {schema}.deleted_identities WHERE resource_id=%s',
                                         (resource_id,)).fetchone() is not None
        return {'status': 'conflict' if live else ('tombstoned' if deleted else 'not_found'),
                'resource_id': resource_id, 'tombstoned': deleted, 'live': live is not None,
                'live_revision': int(live['revision']) if live else None}

    def install(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return

            def initialize(connection: Any) -> None:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init', 0))"
                )
                tables = {
                    str(row["table_name"])
                    for row in connection.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=current_schema() AND table_type='BASE TABLE'"
                    ).fetchall()
                }
                if not tables:
                    for statement in _DDL:
                        connection.execute(statement)
                    connection.execute(
                        "INSERT INTO registry_meta(key, value) VALUES ('schema', %s)", (SCHEMA_VERSION,),
                    )
                    from management_common.directory.dependencies import guard_new_table
                    guard_new_table(connection, table='"' + self.database.schema + '".registry_documents',
                        kind='resource', key="collection || ':' || {row}.document_id",
                        watched=['collection', 'document_id', 'document_json'],
                        condition=GUARD_CONDITION)
                # Existing stores are used as they stand. A format label or an
                # unrelated table cannot establish whether a particular query
                # works; required structures are exercised by that query.
                # Only a newly created store receives the bootstrap label.

            with self.database.install_schema() as connection:
                initialize(connection)
                projected = connection.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_rewrite r JOIN pg_depend d
                          ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
                        WHERE r.ev_class=to_regclass('current_resource_documents')
                          AND d.refclassid='pg_class'::regclass AND d.refobjid=to_regclass('domain_live_records')
                    )
                """).fetchone()[0]
                if not projected:
                    initialize_current_owner_tables(connection, self.database.schema)
                else:
                    content_directories.upgrade_shape(connection, self.database.schema)
                if connection.execute("""
                    SELECT 1 FROM registry_documents source
                    WHERE source.collection=ANY(%s) AND NOT EXISTS (
                        SELECT 1 FROM current_resource_documents target
                        WHERE (target.collection, target.document_id, target.revision, target.document_json)
                            = (source.collection, source.document_id, source.revision, source.document_json)
                    ) LIMIT 1
                """, (list(collection_tables()),)).fetchone():
                    raise RuntimeError("Existing registrations require the directory owner transfer")
            self._ready = True

    def revision(self, collection: str) -> int:
        with self.database.read_current() as connection:
            row = connection.execute(
                "SELECT revision FROM registry_collections WHERE collection=%s", (collection,),
            ).fetchone()
        return int(row["revision"]) if row else 0

    def revisions(self, collections: Iterable[str]) -> dict[str, int]:
        names = sorted({str(value) for value in collections})
        with self.database.read_current() as connection:
            rows = connection.execute(
                "SELECT collection, revision FROM registry_collections WHERE collection = ANY(%s)", (names,),
            ).fetchall()
        found = {str(row["collection"]): int(row["revision"]) for row in rows}
        return {name: found.get(name, 0) for name in names}

    def get(self, collection: str, document_id: str) -> dict[str, Any] | None:
        with self.database.read_current() as connection:
            row = connection.execute(
                f"SELECT document_json FROM {collection_table(collection)} WHERE collection=%s AND document_id=%s",
                (collection, str(document_id)),
            ).fetchone()
        return None if row is None else located_record(row["document_json"])

    def get_many(self, collection: str, document_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = sorted({str(value) for value in document_ids if str(value)})
        if not ids:
            return {}
        with self.database.read_current() as connection:
            rows = connection.execute(
                f"SELECT document_id, document_json FROM {collection_table(collection)} "
                "WHERE collection=%s AND document_id = ANY(%s)",
                (collection, ids),
            ).fetchall()
        return {str(row["document_id"]): located_record(row["document_json"]) for row in rows}

    def document_revisions(self, collection: str, document_ids: Iterable[str]) -> dict[str, int]:
        """Read small revision keys before fetching changed document bodies."""
        ids = sorted({str(value) for value in document_ids if str(value)})
        if not ids:
            return {}
        with self.database.read_current() as connection:
            rows = connection.execute(
                f"SELECT document_id, revision FROM {collection_table(collection)} "
                "WHERE collection=%s AND document_id = ANY(%s)",
                (collection, ids),
            ).fetchall()
        return {str(row["document_id"]): int(row["revision"]) for row in rows}

    def snapshot(self, collection: str) -> tuple[int, dict[str, dict[str, Any]]]:
        """Every document of a collection and the revision they were read at."""
        with self.database.snapshot() as connection:
            row = connection.execute(
                "SELECT revision FROM registry_collections WHERE collection=%s", (collection,),
            ).fetchone()
            rows = connection.execute(
                f"SELECT document_id, document_json FROM {collection_table(collection)} WHERE collection=%s ORDER BY document_id",
                (collection,),
            ).fetchall()
        return (int(row["revision"]) if row else 0), {
            str(item["document_id"]): located_record(item["document_json"]) for item in rows
        }

    def readonly_snapshots(self, *collections: str) -> dict[str, tuple[int, dict[str, dict[str, Any]]]]:
        """Persisted facts without bootstrap, migration, caches or ambient writes.

        An absent collection in an installed store is empty. Missing storage or
        incompatible fields are errors, never evidence of an empty registry.
        """
        names = tuple(dict.fromkeys(collections))
        if not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError("readonly registry snapshots require collection names")
        with self.database.readonly_snapshot() as connection:
            return self._snapshots(connection, names, readonly_facts=True)

    @staticmethod
    def _snapshots(connection, names, *, readonly_facts=False):
        revisions = {row['collection']: int(row['revision']) for row in connection.execute(
            'SELECT collection, revision FROM registry_collections WHERE collection = ANY(%s)',
            (list(names),)).fetchall()}
        result = {name: (revisions.get(name, 0), {}) for name in names}
        for table, kinds in collection_groups(names):
            rows = connection.execute(
                f'SELECT collection, document_id, document_json FROM {table} '
                'WHERE collection = ANY(%s) ORDER BY collection, document_id', (kinds,)
            ).fetchall()
            for row in rows:
                document = located_record(row['document_json'])
                if readonly_facts and not isinstance(document, dict):
                    raise RuntimeError("Registry document must be an object for readonly facts")
                result[row['collection']][1][row['document_id']] = document
        return result

    def readonly_snapshot(self, collection: str) -> tuple[int, dict[str, dict[str, Any]]]:
        return self.readonly_snapshots(collection)[collection]

    def snapshots(self, *collections: str) -> dict[str, tuple[int, dict[str, dict[str, Any]]]]:
        """Related collection revisions and contents in one committed snapshot."""
        if not collections:
            return {}
        with self.database.snapshot() as connection:
            return self._snapshots(connection, collections)

    def changes_since(self, collection: str, revision: int) -> tuple[int, dict[str, dict[str, Any]], int]:
        """Documents written after ``revision``, the current revision and document count."""
        table = collection_table(collection)
        with self.database.snapshot() as connection:
            row = connection.execute(
                "SELECT revision FROM registry_collections WHERE collection=%s", (collection,),
            ).fetchone()
            rows = connection.execute(
                f"SELECT document_id, document_json FROM {table} "
                "WHERE collection=%s AND revision > %s",
                (collection, int(revision)),
            ).fetchall()
            count = connection.execute(
                f"SELECT count(*) AS n FROM {table} WHERE collection=%s", (collection,),
            ).fetchone()
        return (int(row["revision"]) if row else 0), {
            str(item["document_id"]): located_record(item["document_json"]) for item in rows
        }, int(count["n"])

    def documents(self, collection: str) -> dict[str, dict[str, Any]]:
        """Every document of a collection, ordered by document id."""
        return self.snapshot(collection)[1]

    def ids(self, collection: str) -> list[str]:
        with self.database.read_current() as connection:
            rows = connection.execute(
                f"SELECT document_id FROM {collection_table(collection)} WHERE collection=%s ORDER BY document_id", (collection,),
            ).fetchall()
        return [str(row["document_id"]) for row in rows]

    @contextmanager
    def writer(self, *collections: str, connection: Any = None, registration_paths=None) -> Iterator[RegistryWriter]:
        """A transaction that holds the write lock of each named collection."""
        names_set = {str(value) for value in collections}
        names = tuple(sorted(names_set))
        if not names:
            raise ValueError("registry transaction requires a collection")
        current = self.database._current_connection()
        outermost = connection is None and (current is None or not current.in_transaction)
        if connection is not None and not connection.in_transaction:
            raise ValueError('Borrowed registry writer requires an active owning transaction')
        context = self.database.transaction() if connection is None else nullcontext(connection)
        if registration_paths is not None and (not outermost or len(names) != 1 or names[0] not in COLLECTIONS):
            # A borrowed transaction can make additional, currently unknown path decisions.
            registration_paths = None
        with context as connection:
            if registration_paths is not None:
                from management_common.directory.cleanup_store import get_directory_cleanup_store
                registration_paths = get_directory_cleanup_store().lock_registration_paths(connection, registration_paths)
            elif names_set.intersection(COLLECTIONS):
                from management_common.directory.dependencies import installed
                if installed(connection):
                    from management_common.directory.cleanup_store import DirectoryCleanupStore
                    DirectoryCleanupStore().lock(connection)
            for name in names:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (self.database.schema + ":registry:" + name,),
                )
            writer = RegistryWriter(connection, names, self.database.schema, registration_paths)
            yield writer
        writer.committed = outermost


_STORE: RegistryStore | None = None
_STORE_LOCK = threading.Lock()


def get_registry_store() -> RegistryStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = RegistryStore()
        return _STORE


def reset_registry_store_for_tests() -> None:
    global _STORE
    with _STORE_LOCK:
        _STORE = None


REGISTRY_CHANGE_PREFIX = "registry:"


def registry_change_key(collection: str, document_id: str) -> str:
    """The change path under which a registry document write is announced."""
    return f"{REGISTRY_CHANGE_PREFIX}{collection}/{document_id}"


def parse_registry_change_key(value: object) -> tuple[str, str] | None:
    """``(collection, document_id)`` of a registry change path, else ``None``."""
    text = str(value or "").strip()
    if not text.startswith(REGISTRY_CHANGE_PREFIX):
        return None
    collection, separator, document_id = text[len(REGISTRY_CHANGE_PREFIX):].partition("/")
    if not collection or not separator or not document_id:
        return None
    return collection, document_id


def announce_registry_changes(
    collection: str,
    changes: Mapping[str, str],
    *,
    resource_type: str = "",
) -> None:
    """Tell ResourceService that registry documents changed (``{id: kind}``).

    Index projections also compare registry revisions on every reconcile, so a
    failed announcement only delays the index.
    """
    if not changes:
        return
    import logging

    from . import get_resource_service

    service = get_resource_service()
    for document_id, kind in sorted(changes.items()):
        try:
            service.notify_source_changed(
                path=registry_change_key(collection, document_id),
                resource_id=document_id if resource_type else "",
                resource_type=resource_type, kind=kind,
            )
        except Exception:  # noqa: BLE001 - the reconcile pass still sees the new revision
            logging.getLogger(__name__).warning(
                "registry change announcement failed for %s/%s", collection, document_id, exc_info=True,
            )


def registered_paths(*, connection):
    """The locked, current independently registered content locations."""
    from pathlib import Path
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.instance.locations import located_path
    from .registry_directory_records import locations
    get_directory_cleanup_store().lock(connection)
    with get_registry_store().writer(*COLLECTIONS, connection=connection) as writer:
        return tuple(Path(located_path(item['path'])) for collection in COLLECTIONS
                     for document in writer.documents(collection).values()
                     for item in locations(collection, document))
