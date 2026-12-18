"""Forward committed PostgreSQL task hints to each Web process's local feed."""
from management_common.tasks.schema import schema_name
import json
import logging
import threading

import psycopg

from management_common.portal.database import portal_database_url
from management_common.state.notifications import CHANNEL
from management_common.tasks.schema import TASK_CHANGES
from management_common.postgres_notifications import listen, schema_payloads
from .bus import get_notification_hub


def forward(hub, payload):
    domain, _, identity = payload.partition(":")
    if domain != TASK_CHANGES.domain:
        return
    if identity == "*":
        hub.publish("portal.gateway.reconnected", {})
        return
    try:
        key = json.loads(identity)
    except (ValueError, RecursionError):
        return
    if isinstance(key, list) and len(key) == 2 and all(isinstance(v, str) and v for v in key):
        hub.publish("portal.task.changed.identity", {"kind": key[0], "task_id": key[1]})


def start_task_listener():
    dsn = portal_database_url()
    schema = schema_name()
    stop = threading.Event()
    hub = get_notification_hub()

    def run():
        while not stop.is_set():
            try:
                with listen(dsn, CHANNEL, connect_timeout=3) as conn:
                    hub.publish("portal.gateway.reconnected", {})
                    while not stop.is_set():
                        for hint in schema_payloads(conn, schema, timeout=0.5):
                            forward(hub, hint)
            except (psycopg.Error, OSError, ValueError):
                # The local subscription socket may disappear before the
                # PostgreSQL listener can deliver an OperationalError.
                logging.getLogger(__name__).warning("Task notification subscription interrupted", exc_info=True)
                stop.wait(1)

    thread = threading.Thread(target=run, name="web-task-changes", daemon=True)
    thread.start()

    def close():
        stop.set()
        thread.join(timeout=5)

    return close
