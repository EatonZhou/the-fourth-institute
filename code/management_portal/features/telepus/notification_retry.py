"""A failed Mailbox watch resumes through the Web task scanner."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from management_common.clock import utc_now
from management_common.tasks import store as tasks

KIND = "telepus.notification_retry"


def active(conn, actor):
    rows = tasks.list_tasks(conn, kind=KIND, actor=actor, unfinished=True, limit=1)
    return rows[0] if rows else None


def defer(conn, actor, failures, retry_at, previous=None):
    identity = previous["task_id"] if previous else uuid4().hex
    due = datetime.fromtimestamp(retry_at, timezone.utc)
    if not previous:
        tasks.enqueue(conn, kind=KIND, task_id=identity, actor=actor, subject=actor,
                      payload={"actor": actor}, deadline_at=max(due, utc_now()) + timedelta(days=1))
    match = tasks.Match(attempt=tasks.current_attempt()) if previous else tasks.Match()
    tasks.record(conn, KIND, identity, match=match, requeue=bool(previous), merge={"progress": {"failures": failures}},
                 values={"next_attempt_at": due})


def reset(conn, actor):
    tasks.record(conn, KIND, match=tasks.Match(actor=actor, states=tasks.OPEN_STATES), terminal="cancelled")


def run(task_id, payload):
    from .router_store import RouterStore
    from .notifications import Notifications
    from .portal_client import PortalClient

    notifications = Notifications(RouterStore(), PortalClient(channel="weixin"))
    return notifications.scan(payload["actor"], retry_id=task_id)


def expire(task_id, payload, reason):
    # The subscription resumes at its saved boundary after the scanner closes this retry.
    pass
