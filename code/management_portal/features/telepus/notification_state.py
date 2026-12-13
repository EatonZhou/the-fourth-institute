"""Durable reminder preferences, watch identity, retry scheduling and reset."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from management_common.clock import utc_now
from management_common.state import reads
from management_common.tasks import store as tasks
from .outbound_tasks import WEIXIN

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


# Mailbox categories that are watched and reminded about.
CATEGORIES = ('mention', 'question')


class NotificationState:
    def __init__(self, router):
        self.router = router

    def _rows(self, actor):
        self.router.init_schema()
        with self.router.connect() as c:
            return {r['category']: dict(r) for r in c.execute(
                'SELECT category,enabled,mode FROM notification_preferences WHERE portal_actor=?', (actor,)).fetchall()}

    def preferences(self, actor):
        """Which Mailbox categories are watched (question is on for each and digest)."""
        rows = self._rows(actor)
        return {category: bool((rows.get(category) or {}).get('enabled')) for category in CATEGORIES}

    def settings_view(self, actor):
        """The user-facing settings: mention on/off, question each/digest/off, lineage_failure on/off."""
        rows = self._rows(actor)
        question = rows.get('question') or {}
        failure = rows.get('lineage_failure')
        return {'mention': bool((rows.get('mention') or {}).get('enabled')),
                'question': (question.get('mode') or 'each') if question.get('enabled') else 'off',
                'lineage_failure': True if failure is None else bool(failure['enabled'])}

    def question_mode(self, actor):
        return self.settings_view(actor)['question']

    def forwards_lineage_failure(self, actor):
        return self.settings_view(actor)['lineage_failure']

    @staticmethod
    def watch_key(actor):
        return "telepus:watch:" + reads.actor_key(actor)

    def clear(self, actor):
        with self.router.connect() as c:
            c.execute('DELETE FROM notification_preferences WHERE portal_actor=?', (actor,))
            c.execute('DELETE FROM meta WHERE key=?', ('notification-digest:' + actor,))
            c.execute('DELETE FROM notification_deliveries WHERE portal_actor=?', (actor,))
            reset(c.raw, actor)
            reads.forget_conversation(c.raw, self.watch_key(actor))
            match = tasks.Match(actor=actor, states=tasks.OPEN_STATES,
                                payload_contains={"item": {"notification_actor": actor}})
            tasks.record(c.raw, WEIXIN, match=match, cancelled_at=tasks.NOW,
                         values={"next_attempt_at": tasks.NOW}, touch=False)
