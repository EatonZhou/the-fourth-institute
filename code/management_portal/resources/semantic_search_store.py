"""Saved searches and frozen run inputs owned by the search domain."""
from __future__ import annotations
from management_common.tasks import store as task_store
from management_common.tasks.attempts import current_attempt

from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

import threading
import logging
from contextlib import contextmanager, nullcontext
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from . import semantic_search_storage as storage
from .semantic_search_runs import SearchRunSuperseded
from ..tools.semantic_search_surfaces import RESOURCE_SCOPES

_identity_transaction = threading.local()


def _notify(identifiers):
    from management_portal.resources import get_resource_service
    try:
        for identifier in sorted(identifiers):
            get_resource_service().notify_source_changed(resource_type='search', resource_id=identifier, kind='updated')
    except Exception:
        logging.getLogger(__name__).warning('Search index notification failed; reconciliation will retry', exc_info=True)

DDL = storage.DDL


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase('semantic_search', 'searches', DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def _read_job(connection, search_id, surfaces, *, lock):
    # Writers acquire the job before the task, just like deletion and input freeze.
    suffix = " FOR UPDATE OF j" if lock else ""
    row = connection.execute(storage.select_rows() + " WHERE j.search_id=%s AND j.surface=ANY(%s)" + suffix,
                             (search_id, list(surfaces))).fetchone()
    return storage.decode(row)


class SearchStore:
    def __init__(self, surface: str, *, limit: int | None, surfaces: tuple[str, ...] | None = None):
        self.surface, self.limit = surface, limit
        self.surfaces = surfaces or (surface,)
        self._local = threading.local()

    @contextmanager
    def locked(self):
        if getattr(self._local, 'connection', None) is not None:
            yield
            return
        self._local.changed = set()
        with database().transaction(self.surface) as connection:
            self._local.connection = connection
            try:
                yield
            finally:
                self._local.connection = None
        if self._local.changed:
            pending = getattr(_identity_transaction, 'changed', None)
            if pending is not None:
                pending.update(self._local.changed)
            else:
                _notify(self._local.changed)

    def load(self):
        with self._read() as connection:
            rows = connection.execute(storage.select_rows()+" WHERE j.surface=ANY(%s) ORDER BY (t.payload->>'search_created_at')::timestamptz,j.search_id", (list(self.surfaces),))
            return [storage.decode(row) for row in rows]

    def recent(self, surface, *, project, limit, creator=None, include_search_id=""):
        """Select just the page, keeping load() order for equal update seconds."""
        if surface not in self.surfaces:
            raise ValueError("Search belongs to another surface")
        where = " WHERE j.surface=%s"
        args = [surface]
        if project is not None:
            where += " AND j.project=%s"
            args.append(project)
        priority = ""
        if creator is not None:
            # A refresh changes the task actor, not the original search creator.
            predicate = "coalesce(nullif(t.payload->>'creator',''),t.actor)=%s"
            args.append(creator)
            if include_search_id:
                predicate += " OR j.search_id=%s"
                priority = "(j.search_id=%s) DESC, "
                args.extend([include_search_id, include_search_id])
            where += f" AND ({predicate})"
        with self._read() as connection:
            rows = connection.execute(storage.select_rows() + where + f"""
                ORDER BY {priority}date_trunc('second',t.updated_at) DESC,
                         (t.payload->>'search_created_at')::timestamptz,j.search_id
                LIMIT %s""", (*args, limit))
            return [storage.decode(row) for row in rows]

    def _read(self):
        connection = getattr(self._local, 'connection', None)
        return nullcontext(connection) if connection is not None else database().read()

    def get(self, search_id):
        with self._read() as connection:
            return _read_job(connection, search_id, self.surfaces,
                             lock=getattr(self._local, 'connection', None) is not None)

    def _record(self, job):
        record = dict(job)
        record.setdefault('surface', self.surface)
        if record['surface'] not in self.surfaces:
            raise ValueError('Search belongs to another surface')
        return record

    def _changed(self, identifiers, removed):
        targets = {row[0] for row in removed}
        connection = self._local.connection
        if targets:
            from management_common.state import deletions
            for search, task_id in sorted((r[0],r[1]) for r in removed):
                cause = "delete-search:" + search
                if not deletions.get(connection, "search", search):
                    deletions.record(connection, "search", search, deleted_by="", cause=cause, title=search)
                if not task_id:
                    continue
                row = connection.execute(f"""SELECT payload->>'surface' AS surface,
                                       coalesce(nullif(payload->>'creator',''),actor) AS creator,
                                       (payload->>'run_generation')::bigint AS generation FROM {storage.table()}
                                       WHERE kind=%s AND task_id=%s""",(storage.KIND,task_id)).fetchone()
                if row:
                    obj = {"kind": "search", "resource_id": search, "surface": row["surface"],
                           "created_by": row["creator"], "run_generation": row["generation"]}
                    deletions.enqueue_cleanup(connection,"SocietyService","delete-search:"+search,
                                              objects=[obj],
                                              actor=obj["created_by"],subject=search)
            _clear_run_inputs(connection, targets)
        self._local.changed.update([*identifiers, *targets])

    def progress(self, run, fields, *, message_id):
        changed = storage.progress(self._local.connection, run, fields, message_id=message_id)
        if changed:
            self._local.changed.add(run.search_id)
        return changed

    def _trim(self, connection):
        if self.limit is None:
            return []
        surfaces = list(self.surfaces)
        # Avoid visiting every frozen task payload when there is no overflow.
        if not connection.execute("SELECT 1 FROM jobs WHERE surface=ANY(%s) OFFSET %s LIMIT 1",
                                  (surfaces, self.limit)).fetchone():
            return []
        # An in-flight run may outlive the history window. Defer its removal
        # until a terminal write or a later admission, including after restart.
        return connection.execute(f"""
            DELETE FROM jobs WHERE search_id IN (
                SELECT search_id FROM (
                    SELECT j.search_id,t.state FROM jobs j JOIN {storage.table()} t
                        ON t.task_id=j.current_task_id AND t.kind=%s
                    WHERE j.surface=ANY(%s)
                    ORDER BY (t.payload->>'search_created_at')::timestamptz DESC NULLS LAST,j.search_id DESC
                    OFFSET %s
                ) overflow WHERE state=ANY(%s)
            ) RETURNING search_id,current_task_id""",
            (storage.KIND, surfaces, self.limit, list(task_store.FINAL_STATES))).fetchall()

    def save(self, job, *, require_active=False):
        """Write one search under the store lock, preserving unrelated rows."""
        connection = getattr(self._local, 'connection', None)
        if connection is None:
            raise RuntimeError(f'{self.surface} must be locked before it is written')
        record = self._record(job)
        storage.save(connection, record, require_active=require_active)
        self._changed([record['search_id']], self._trim(connection))

    def remove(self, job, actor):
        from management_common.state import deletions
        with self.locked():
            conn = self._local.connection
            search = job["search_id"]
            removed = conn.execute("DELETE FROM jobs WHERE search_id=%s AND surface=%s RETURNING search_id,current_task_id",
                                (search, job["surface"])).fetchall()
            if not removed:
                raise KeyError("semantic search not found")
            deletions.record(conn, "search", search, deleted_by=actor, cause="delete-search:" + search,
                             title=job.get("query") or "", owner_id=job.get("created_by") or "",
                             project_id=job.get("project") or "")
            self._changed([], removed)

    def write(self, jobs):
        """Replace this store's set, for explicit identity migrations and maintenance."""
        connection = getattr(self._local, 'connection', None)
        if connection is None:
            raise RuntimeError(f'{self.surface} must be locked before it is written')
        records = list(jobs)
        identifiers = [job['search_id'] for job in records]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError('Duplicate search identity')
        removed = connection.execute('DELETE FROM jobs WHERE surface=ANY(%s) AND NOT(search_id=ANY(%s)) RETURNING search_id,current_task_id', (list(self.surfaces), identifiers)).fetchall()
        for original in records:
            storage.save(connection, self._record(original))
        self._changed(identifiers, [*removed, *self._trim(connection)])


PAPER_SEARCHES = SearchStore('paper', limit=None)
KNOWLEDGE_SEARCHES = SearchStore('knowledge', limit=200, surfaces=RESOURCE_SCOPES)
BOARD_SEARCHES = SearchStore('wall', limit=300)


def resource_job(search_id):
    """Search IDs are global. Share one point read across all unlocked surfaces."""
    surfaces = []
    for store in (PAPER_SEARCHES, KNOWLEDGE_SEARCHES, BOARD_SEARCHES):
        if getattr(store._local, "connection", None) is None:
            surfaces.extend(store.surfaces)
        else:
            # A writer must see its own changes and keep its existing row lock.
            job = store.get(search_id)
            if job is not None:
                return job
    if surfaces:
        with database().read() as connection:
            return _read_job(connection, search_id, surfaces, lock=False)
    return None


@contextmanager
def identity_lock():
    if getattr(_identity_transaction, 'changed', None) is not None:
        yield
        return
    changed = set()
    _identity_transaction.changed = changed
    try:
        with database().transaction('identity'):
            yield
    finally:
        _identity_transaction.changed = None
    # Index readers use separate connections. Publish only after the outer
    # identity transaction commits; exceptions discard pending notifications.
    if changed:
        _notify(changed)


def _current_input(connection, search_id, identity, *, lock=False):
    row = connection.execute(f"""SELECT t.task_id, t.payload->'input' AS input, j.surface,
            coalesce(nullif(t.payload->>'creator',''),t.actor) AS creator
        FROM jobs j JOIN {storage.table()} t ON t.kind=%s AND t.task_id=j.current_task_id
        WHERE j.search_id=%s AND t.state IN ('queued','running') AND t.cancel_requested_at IS NULL"""
        + (" FOR SHARE OF j FOR UPDATE OF t" if lock else ""), (storage.KIND, search_id)).fetchone()
    if (not row or identity.get("search_id") != search_id or identity.get("created_by") != row["creator"]
            or identity.get("surface") != row["surface"]
            or row["task_id"] != storage.task_id(search_id, identity.get("run_generation"))):
        raise SearchRunSuperseded("semantic search run is no longer current")
    if row["input"] is not None and row["input"]["identity"] != identity:
        raise ValueError("Search input identity changed")
    return row


def run_input(search_id, identity, create):
    with database().read() as connection:
        current = _current_input(connection, search_id, identity)
    if current["input"] is not None:
        return current["input"]
    # Catalog reads can cross service boundaries. Build outside the transaction
    # and accept a concurrent winner only for this exact run.
    payload = create()
    if payload["identity"] != identity:
        raise ValueError("Search input identity changed")
    with database().transaction() as connection:
        row = _current_input(connection, search_id, identity, lock=True)
        if row["input"] is not None:
            return row["input"]
        attempt = current_attempt()
        if attempt and attempt["kind"] == storage.KIND and attempt["task_id"] != row["task_id"]:
            raise SearchRunSuperseded("search task lease expired")
        guard = task_store.Match(attempt=attempt if attempt and attempt["kind"] == storage.KIND else None,
                                 states=("queued", "running"), uncancelled=True)
        if not task_store.record(connection, storage.KIND, row["task_id"], match=guard,
                                 merge={"payload": {"input": payload}}):
            raise SearchRunSuperseded("search task lease expired")
        return payload


def stored_run_input(search_id, generation=None):
    with database().read() as connection:
        if generation is None:
            row = connection.execute(f"""SELECT t.payload->'input' FROM jobs j JOIN {storage.table()} t
                ON t.kind=%s AND t.task_id=j.current_task_id WHERE j.search_id=%s""",
                (storage.KIND,search_id)).fetchone()
        else:
            row = connection.execute(f"""SELECT payload->'input' FROM {storage.table()} WHERE kind=%s AND task_id=%s
                AND EXISTS (SELECT 1 FROM jobs WHERE search_id=%s)""",
                (storage.KIND,storage.task_id(search_id,generation),search_id)).fetchone()
        return row[0] if row else None


def search_ids():
    """Every Search ID with a current business record."""
    with database().read() as connection:
        return {row[0] for row in connection.execute('SELECT search_id FROM jobs')}


def fingerprint():
    with database().read() as connection:
        return connection.execute(f"""SELECT md5(coalesce(string_agg(j::text || t.updated_at::text || t.state,''
            ORDER BY j.surface,j.search_id),'')) FROM jobs j JOIN {storage.table()} t
            ON t.kind=%s AND t.task_id=j.current_task_id""",(storage.KIND,)).fetchone()[0]


def _clear_run_inputs(connection, subjects):
    """Only actual removals clear all generations, in the deletion transaction."""
    removed = {"payload": [("input",)]}
    task_store.record(connection, storage.KIND,
        match=task_store.Match(subjects=subjects, states=task_store.OPEN_STATES),
        cancelled_at=task_store.NOW, values={"next_attempt_at": task_store.WAKE}, remove=removed)
    remaining = task_store.Match(subjects=subjects, present=("payload", "input"), states=task_store.FINAL_STATES)
    task_store.record(connection, storage.KIND, match=remaining, remove=removed)


def invocation_state(conn, actor, surface, search_id, *, lock=False):
    """Read the search authority in the invocation owner's transaction snapshot."""
    from management_common.portal.database import _database_schema
    row = conn.execute(f"""SELECT (t.payload->>'run_generation')::bigint AS generation,
                                t.state,t.cancel_requested_at
                           FROM "{_database_schema('semantic_search')}".jobs j JOIN {storage.table()} t
                           ON t.kind='semantic-search' AND t.task_id=j.current_task_id
                           WHERE j.surface=%s AND j.search_id=%s AND coalesce(nullif(t.payload->>'creator',''),t.actor)=%s"""
                       + (" FOR SHARE OF j,t" if lock else ""), (surface,search_id,actor)).fetchone()
    return dict(row) if row else None


def historical_state(conn, actor, surface, search_id, generation):
    row = conn.execute(f"""SELECT state FROM {storage.table()}
                           WHERE kind=%s AND task_id=%s AND payload->>'surface'=%s
                             AND coalesce(nullif(payload->>'creator',''),actor)=%s""",
                       (storage.KIND, storage.task_id(search_id, generation), surface, actor)).fetchone()
    return row["state"] if row else None


def terminate_task(conn, search_id, generation, terminal, error):
    task_store.record(conn, storage.KIND, storage.task_id(search_id, generation),
                      match=task_store.Match(states=task_store.OPEN_STATES),
                      terminal=terminal, cancelled_at=task_store.NOW if terminal == "cancelled" else None,
                      values={"last_error": error})
