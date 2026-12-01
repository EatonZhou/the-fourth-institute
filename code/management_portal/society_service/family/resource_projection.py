"""Publish committed Lineage and Family changes from a durable, coalescing queue."""
from __future__ import annotations

import logging
import threading
from uuid import uuid4


def install(connection):
    if connection.execute("""SELECT to_regclass(quote_ident(current_schema()) ||
        '.collaboration_projection_work') AS existing""").fetchone()['existing']:
        _queue_existing_tombstones(connection)
        return
    connection.execute("""CREATE TABLE collaboration_projection_work (
        resource_id text PRIMARY KEY, lease_token text NOT NULL DEFAULT '',
        available_at timestamptz NOT NULL DEFAULT now())""")
    connection.execute("""CREATE INDEX IF NOT EXISTS collaboration_projection_due
        ON collaboration_projection_work(available_at)""")
    connection.execute("""INSERT INTO collaboration_projection_work(resource_id)
        SELECT f.resource_id FROM families f JOIN lineages l USING(lineage_id)
        WHERE f.deleted_at IS NULL AND l.deleted_at IS NULL""")
    _queue_existing_tombstones(connection)


def _queue_existing_tombstones(connection):
    migrated = connection.execute("""INSERT INTO lineage_meta(key,value)
        VALUES ('family_tombstone_publication','ready') ON CONFLICT DO NOTHING RETURNING key""").fetchone()
    if migrated:
        from .storage import purge_published_tombstones
        purge_published_tombstones(connection)
        connection.execute("""INSERT INTO collaboration_projection_work(resource_id)
            SELECT resource_id FROM families WHERE deleted_at IS NOT NULL ORDER BY resource_id
            ON CONFLICT DO NOTHING""")


def enqueue(connection, resource_id):
    connection.execute("""INSERT INTO collaboration_projection_work(resource_id) VALUES (%s)
        ON CONFLICT(resource_id) DO UPDATE SET lease_token='',
        available_at=now()""", (resource_id,))


def enqueue_family_changes(connection, previous, current):
    """Address changed blocks only. Project and privacy changes affect every live Family."""
    before, after = ({b["id"]: b["family"] for b in graph.get("function_blocks", []) if b.get("family")}
                     for graph in (previous, current))
    scope_changed = any(previous.get(k) != current.get(k)
                        for k in ("project_id", "lineage_membership", "created_by"))
    changed = sorted(key for key in before.keys() | after.keys()
                     if before.get(key) != after.get(key) or scope_changed)
    if changed:
        connection.execute("""
            INSERT INTO collaboration_projection_work(resource_id)
            SELECT resource_id FROM families WHERE family_id=ANY(%s) ORDER BY resource_id
            ON CONFLICT(resource_id) DO UPDATE SET lease_token='',available_at=now()
        """, (changed,))


class FamilyResourceProjectionWorker:
    def __init__(self, *, poll_seconds: float = 1):
        self._poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread = None

    def reconcile(self) -> int:
        from .. import resource_client
        from ..lineage import state
        from ..state_store import get_lineage_data_store

        database = get_lineage_data_store().database
        lease = uuid4().hex
        claim = database.write(lambda c: c.execute("""
            UPDATE collaboration_projection_work SET available_at=now()+interval '1 minute',
                lease_token=%s
            WHERE resource_id=(SELECT resource_id FROM collaboration_projection_work
                WHERE available_at<=now() ORDER BY available_at,resource_id
                LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING resource_id
        """, (lease,)).fetchone())
        if claim is None:
            return 0
        resource_id = claim['resource_id']
        if resource_id.startswith('family_'):
            resource_client.sync_families([resource_id], include_deleted=True)
        else:
            state._publish_lineage_resource_projection(resource_id, None)
        database.write(lambda c: c.execute("""
            DELETE FROM collaboration_projection_work WHERE resource_id=%s AND lease_token=%s
        """, (resource_id, lease)))
        return 1

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='family-resource-projection', daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                if self.reconcile():
                    continue
            except Exception:
                logging.getLogger(__name__).exception('Collaboration resource publication deferred')
            self._stop.wait(self._poll_seconds)

    def stop(self, timeout=15):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
