from __future__ import annotations

import copy
import hashlib
import json
import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

from management_common.execution.association import current_execution_id
from management_common.portal.database import portal_database
from .service_ports import service_ports
from .content_change_storage import LAYOUT, install


_CAPTURE = ContextVar("resource_content_changes", default=None)
LOGGER = logging.getLogger(__name__)


class ContentChangeStore:
    """Immutable, execution-scoped snapshots supplied by the writing domain."""

    def __init__(self):
        self.database = portal_database(schema="resource_registry", transaction_owner="resource_content_changes")

    def install(self):
        install(self.database)
        from .content_retention import install as install_retention
        install_retention(self.database)

    def append(self, execution_id, actor, change):
        with LAYOUT.connection(self.database) as (db, table):
            db.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES (%s,%s,%s,%s)',
                       (change["change_id"],execution_id,actor,json.dumps(change,ensure_ascii=False)))
            from .content_retention import recorded
            recorded(db,table,change)

    def for_execution(self, execution_id, actor):
        with LAYOUT.connection(self.database) as (db, table):
            rows = db.execute(
                f'SELECT payload FROM {table} WHERE execution_id=%s AND actor=%s ORDER BY ordinal',
                (execution_id, actor),
            ).fetchall()
        return [row[0] for row in rows]

    def for_changes(self, change_ids):
        """Internal evidence lookup by immutable unique IDs; does not grant receipt access."""
        with LAYOUT.connection(self.database) as (db, table):
            rows = db.execute(
                f'SELECT ordinal, change_id, execution_id, actor, payload FROM {table} '
                'WHERE change_id = ANY(%s)', (change_ids,),
            ).fetchall()
        by_id = {row["change_id"]: {
            **{key: row[key] for key in ("ordinal", "change_id", "execution_id", "actor")},
            "change": row["payload"],
        } for row in rows}
        return [by_id[value] for value in change_ids if value in by_id]


    def protect_validated_recovery(self, change_ids, validate):
        """Validate locked immutable evidence, then commit pins before file writes.

        Only the actual Knowledge consumer supplies the scope/chain validator.
        Ordinary lookup stays read-only and returns existing rows in input order.
        Missing evidence is reported by that consumer with its existing error.
        """
        import psycopg
        from .content_retention import protect_references
        # An independent connection owns this commit. A nested store lookup in a
        # validator cannot accidentally commit the locked evidence transaction.
        with psycopg.connect(self.database.dsn) as db:
            LAYOUT.gate(db)
            table = LAYOUT.address(db)
            rows = db.execute(
                f'SELECT ordinal, change_id, execution_id, actor, payload FROM {table} '
                'WHERE change_id = ANY(%s) ORDER BY change_id FOR KEY SHARE',
                (change_ids,),
            ).fetchall()
            by_id = {row[1]: {
                "ordinal": row[0], "change_id": row[1], "execution_id": row[2],
                "actor": row[3], "change": row[4],
            } for row in rows}
            result = validate([by_id[value] for value in change_ids if value in by_id])
            protect_references(db, table, change_ids, 'knowledge-recovery')
        return result


@contextmanager
def capture_content_changes(*, actor, resource_id):
    execution_id = current_execution_id()
    capture = None
    if execution_id:
        snapshot = service_ports().execution_status(execution_id, include_events=False, include_result=False)
        if (snapshot.get("request") or {}).get("agent_id") != actor:
            capture = {"recorded": 0, "errors": 0, "unconfirmed_reason": "execution_actor_mismatch"}
        elif snapshot.get("status") != "running":
            capture = {"recorded": 0, "errors": 0, "unconfirmed_reason": "execution_not_running"}
        else:
            capture = {"store": ContentChangeStore(), "actor": actor,
                       "execution_id": execution_id, "resource_id": resource_id,
                       "recorded": 0, "errors": 0}
    token = _CAPTURE.set(capture if capture and not capture.get("unconfirmed_reason") else None)
    try:
        yield capture
    finally:
        _CAPTURE.reset(token)


def record_text_change(address, path, before, after, *, before_version=None, after_version=None,
                       version_recovery_change_ids=None):
    """Call after a successful write, while still holding the domain mutation lock."""
    capture = _CAPTURE.get()
    if capture is None or before == after:
        return
    if str(address).partition("/")[0] != capture["resource_id"]:
        raise ValueError("Changed content must belong to the captured resource")
    def snapshot(text, version):
        return {"text": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "version": copy.deepcopy(version or {})}
    change = {"schema": "tfi.resource-content-change.v1",
              "change_id": uuid.uuid4().hex, "resource_id": capture["resource_id"],
              "address": str(address), "path": str(path),
              "execution_id": capture["execution_id"], "actor": capture["actor"],
              "created_at": datetime.now(timezone.utc).isoformat(),
              "before": snapshot(before, before_version), "after": snapshot(after, after_version)}
    if version_recovery_change_ids is not None:
        change["version_recovery_change_ids"] = list(version_recovery_change_ids)
    try:
        capture["store"].append(capture["execution_id"], capture["actor"], change)
        capture["recorded"] += 1
    except Exception:
        # A receipt failure must not report the already-committed write as failed.
        capture["errors"] += 1
        LOGGER.exception("Resource content committed but change receipt failed: %s", address)
