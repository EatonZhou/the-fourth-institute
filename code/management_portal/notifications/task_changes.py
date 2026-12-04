"""Forward committed PostgreSQL task hints to each Web process's local feed."""
import json
import logging
import threading

import psycopg

from management_common.portal.database import _database_schema, portal_database_url, portal_database
from management_common.postgres_notifications import listen, schema_payloads
from .bus import get_notification_hub


def forward(hub, payload):
    try:
        key = json.loads(payload)
    except ValueError:
        return
    if key == []:
        hub.publish("portal.gateway.reconnected", {})
    elif isinstance(key, list) and len(key) == 2 and all(isinstance(v, str) and v for v in key):
        hub.publish("portal.task.changed.identity", {"kind": key[0], "task_id": key[1]})


def start_task_listener():
    dsn = portal_database_url()
    schema = _database_schema("business_tasks")
    stop = threading.Event()
    hub = get_notification_hub()

    def run():
        while not stop.is_set():
            try:
                with listen(dsn, "business_tasks_changed", connect_timeout=3) as conn:
                    hub.publish("portal.gateway.reconnected", {})
                    while not stop.is_set():
                        for hint in schema_payloads(conn, schema, timeout=0.5):
                            forward(hub, hint)
            except psycopg.Error:
                logging.getLogger(__name__).warning("Task notification subscription interrupted", exc_info=True)
                stop.wait(1)

    thread = threading.Thread(target=run, name="web-task-changes", daemon=True)
    thread.start()

    def close():
        stop.set()
        thread.join(timeout=5)

    return close


def visible_changes(actor, keys):
    from management_portal.resources import get_resource_service
    from management_portal.resources.task_reads import _visible

    kinds, ids = zip(*sorted(keys))
    with portal_database(schema="business_tasks").read() as connection:
        rows = connection.execute("""
            SELECT t.kind,t.task_id,t.subject,t.actor FROM tasks t
            JOIN unnest(%s::text[],%s::text[]) AS k(kind,task_id) USING(kind,task_id)
            ORDER BY t.kind,t.task_id""", (list(kinds), list(ids))).fetchall()
    return [{key: row[key] for key in ("kind", "task_id", "subject")}
            for row in _visible(rows, actor, get_resource_service())]
