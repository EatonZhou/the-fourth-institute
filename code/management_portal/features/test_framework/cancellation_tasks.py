"""Recover cancellation of an accepted TAU input after the runner exits."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from management_common.terminal_status import TERMINAL_STATUSES
from management_portal.resources import business_tasks
from .tau_residents import TAU_ACTOR

KIND = 'tau-input-cancellation'
DDL = """
CREATE TABLE IF NOT EXISTS input_cancellations (
    message_id TEXT PRIMARY KEY, resident_id TEXT NOT NULL, run_id TEXT NOT NULL,
    case_id TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT ''
);
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase('tau_cleanup', 'test_framework', DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    database().install()


def enqueue(run_id, case_id, resident_id, message_id):
    with database().transaction() as c:
        row = c.execute("""
            INSERT INTO input_cancellations(message_id,resident_id,run_id,case_id,status)
            VALUES (%s,%s,%s,%s,'pending') ON CONFLICT DO NOTHING RETURNING message_id
        """, (message_id, resident_id, run_id, case_id)).fetchone()
        if row:
            business_tasks.enqueue(c, kind=KIND, task_id=message_id, payload={},
                                   deadline_at=datetime.now(timezone.utc) + timedelta(hours=24))


def confirmed(resident_id, message_id):
    with database().read() as c:
        return c.execute("""SELECT 1 FROM input_cancellations
                            WHERE resident_id=%s AND message_id=%s AND status='completed'""",
                         (resident_id, message_id)).fetchone() is not None


def _finish(message_id, status, reason=''):
    with database().transaction() as c:
        c.execute("""UPDATE input_cancellations SET status=%s, reason=%s
                     WHERE message_id=%s AND status='pending'""", (status, reason, message_id))


def run(message_id, payload):
    from management_portal.hatg import isa_client
    from management_portal.society_service.resident.handoff import cancel_resident_invocation

    with database().read() as c:
        row = c.execute("SELECT * FROM input_cancellations WHERE message_id=%s AND status='pending'",
                        (message_id,)).fetchone()
    if not row:
        return None
    resident_id = row['resident_id']
    state = isa_client.call(TAU_ACTOR, 'GetInputState', {
        'resident_id': resident_id, 'message_id': message_id,
    })['input_state']
    if state.get('message_id') != message_id:
        raise ValueError('TAU cancellation observation returned a different input')
    if state.get('state') in TERMINAL_STATUSES:
        _finish(message_id, 'completed')
        return None
    if state.get('state') != 'cancelling':
        cancel_resident_invocation(resident_id, TAU_ACTOR, message_id)
    return 5


def expired(message_id, payload, reason):
    _finish(message_id, 'failed', reason)


def register_handlers():
    business_tasks.register(KIND, run, expired)
