"""Saved searches and frozen run inputs owned by the search domain."""
from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

from psycopg.types.json import Jsonb
import threading
import logging
from collections.abc import Iterable, Mapping
from contextlib import contextmanager, nullcontext
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from . import semantic_search_storage as storage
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

    def _read(self):
        connection = getattr(self._local, 'connection', None)
        return nullcontext(connection) if connection is not None else database().read()

    def get(self, search_id):
        with self._read() as connection:
            return storage.decode(connection.execute(storage.select_rows()+' WHERE j.search_id=%s AND j.surface=ANY(%s)',
                                                     (search_id, list(self.surfaces))).fetchone())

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
                row = connection.execute(f"""SELECT actor,payload FROM {storage.table()}
                                       WHERE kind=%s AND task_id=%s""",(storage.KIND,task_id)).fetchone()
                if row:
                    facts = row["payload"]
                    obj = {"kind": "search", "resource_id":search,"surface":facts["surface"],
                           "created_by":facts.get("creator") or row["actor"],
                           "run_generation":facts["run_generation"]}
                    deletions.enqueue_cleanup(connection,"SocietyService","delete-search:"+search,
                                              objects=[obj],
                                              actor=obj["created_by"],subject=search)
            connection.execute(f"""UPDATE {storage.table()} SET payload=payload-'input',
                cancel_requested_at=CASE WHEN ended_at IS NULL THEN coalesce(cancel_requested_at,now()) ELSE cancel_requested_at END,
                next_attempt_at=CASE WHEN ended_at IS NULL THEN least(next_attempt_at,now()) ELSE next_attempt_at END,
                updated_at=now()
                WHERE kind=%s AND subject=ANY(%s) AND (ended_at IS NULL OR payload ? 'input')""",
                (storage.KIND, sorted(targets)))
        self._local.changed.update([*identifiers, *targets])

    def save(self, job):
        """Write one search under the store lock, preserving unrelated rows."""
        connection = getattr(self._local, 'connection', None)
        if connection is None:
            raise RuntimeError(f'{self.surface} must be locked before it is written')
        record = self._record(job)
        storage.save(connection, record)
        removed = [] if self.limit is None else connection.execute(f"""DELETE FROM jobs WHERE search_id IN
            (SELECT j.search_id FROM jobs j JOIN {storage.table()} t ON t.task_id=j.current_task_id AND t.kind='semantic-search'
             WHERE j.surface=ANY(%s) ORDER BY (t.payload->>'search_created_at')::timestamptz DESC NULLS LAST,j.search_id DESC OFFSET %s) RETURNING search_id,current_task_id""",
            (list(self.surfaces), self.limit)).fetchall()
        self._changed([record['search_id']], removed)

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
        kept = list(jobs) if self.limit is None else list(jobs)[-self.limit:]
        identifiers = [job['search_id'] for job in kept]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError('Duplicate search identity')
        removed = connection.execute('DELETE FROM jobs WHERE surface=ANY(%s) AND NOT(search_id=ANY(%s)) RETURNING search_id,current_task_id', (list(self.surfaces), identifiers)).fetchall()
        for original in kept:
            storage.save(connection, self._record(original))
        self._changed(identifiers, [*removed, *((key, "") for key in dropped_search_ids(jobs, kept) - {row[0] for row in removed})])


PAPER_SEARCHES = SearchStore('paper', limit=None)
KNOWLEDGE_SEARCHES = SearchStore('knowledge', limit=200, surfaces=RESOURCE_SCOPES)
BOARD_SEARCHES = SearchStore('wall', limit=300)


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


def run_input(search_id, identity, create):
    with database().transaction('input:' + search_id) as connection:
        row = connection.execute(f"""SELECT t.task_id,t.payload->'input' AS input FROM jobs j JOIN {storage.table()} t
            ON t.kind=%s AND t.task_id=j.current_task_id WHERE j.search_id=%s
            FOR UPDATE OF t""", (storage.KIND,search_id)).fetchone()
        if not row or ('run_generation' in identity and row['task_id'] != storage.task_id(search_id,identity['run_generation'])):
            from .semantic_search_runs import SearchRunSuperseded
            raise SearchRunSuperseded("semantic search run is no longer current")
        if row['input'] is not None:
            if row['input']['identity'] != identity:
                raise ValueError("Search input identity changed")
            return row['input']
        payload = create()
        connection.execute(f"UPDATE {storage.table()} SET payload=jsonb_set(payload,'{{input}}',%s),updated_at=now() WHERE kind=%s AND task_id=%s",
                           (Jsonb(payload),storage.KIND,row['task_id']))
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


def delete_run_inputs(search_ids: Iterable[str]) -> int:
    targets = sorted(set(search_ids) - {''})
    if not targets:
        return 0
    with database().transaction() as connection:
        return connection.execute(f"UPDATE {storage.table()} SET payload=payload-'input',updated_at=now() "
                                  "WHERE kind=%s AND subject=ANY(%s) AND payload ? 'input'",
                                  (storage.KIND,targets)).rowcount


def dropped_search_ids(before: Iterable[Mapping], after: Iterable[Mapping]) -> set[str]:
    kept = {str(job.get('search_id') or '') for job in after}
    return {str(job.get('search_id') or '') for job in before} - kept - {''}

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


def fence_unprepared(conn, actor, surface, search_id, generation, reason, error):
    """Serialize an early stop with reservation using the search owner's current task."""
    state = invocation_state(conn,actor,surface,search_id,lock=True)
    if state is None:
        return "deleted"
    if state["generation"] != generation:
        historical = conn.execute(f"""SELECT state FROM {storage.table()}
                           WHERE kind=%s AND task_id=%s AND payload->>'surface'=%s
                             AND coalesce(nullif(payload->>'creator',''),actor)=%s""",
                           (storage.KIND,storage.task_id(search_id,generation),surface,actor)).fetchone()
        return historical["state"] if historical and historical["state"] in ("failed","cancelled") else "superseded"
    if state["state"] == "failed":
        return "failed"
    if state["state"] == "cancelled" or state["cancel_requested_at"]:
        return "cancelled"
    if state["state"] == "succeeded":
        raise ValueError("Completed search has no unprepared invocation to terminate")
    terminal = "failed" if reason == "failed" else "cancelled"
    conn.execute(f"""UPDATE {storage.table()} SET state=%s, ended_at=now(),updated_at=now(),last_error=%s,
                     lease_owner=NULL,lease_until=NULL, cancel_requested_at=CASE WHEN %s THEN now() END
                     WHERE kind=%s AND task_id=%s AND ended_at IS NULL""",
                 (terminal,error,terminal=="cancelled",storage.KIND,storage.task_id(search_id,generation)))
    return terminal
