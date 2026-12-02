"""Publish committed Lineage and Family changes from a durable, coalescing queue."""
from __future__ import annotations

import logging
import threading
from uuid import uuid4
from .storage import enqueue as enqueue, enqueue_family_changes as enqueue_family_changes, install_projection_queue as install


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
