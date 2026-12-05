"""Transactional admission and lookup of Society's recoverable background work."""
from uuid import uuid4

from management_common.canonical_json import canonical_json
from management_common.tasks import store
from .publication_tasks import table

DUTY = "society.family_input_duty"
NOTICE = "society.family_recovery_notice"
EFFECT = "society.effect_cleanup"
REPAIR = "society.question_repair"
ACTIVE = store.ACTIVE


def lock(c, kind, key):
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
              (canonical_json([kind, *key]),))


def current(c, kind, key, *, writing=False):
    if writing:
        lock(c, kind, key)
    return c.execute(
        f"SELECT * FROM {table()} WHERE kind=%s AND subject=%s AND payload->'key'=%s::jsonb "
        f"AND state IN {ACTIVE}" + (" FOR UPDATE" if writing else ""),
        (kind, key[0], canonical_json(list(key))),
    ).fetchone()


def admit(c, kind, key, facts, *, deadline=None, due=None, task_id=None):
    identifier = task_id or uuid4().hex
    facts = dict(facts)
    if kind in {DUTY, NOTICE}:
        identity = key if kind == DUTY else (key[0], facts["resident_id"], facts["message_id"], "recovery_notice")
        facts["identity"] = c.execute("SELECT %s::jsonb::text AS identity",
                                      (canonical_json(list(identity)),)).fetchone()["identity"]
    store.enqueue(c, kind=kind, task_id=identifier, subject=key[0],
                  deadline_at=deadline, payload={**facts, "key": list(key)})
    if due is not None:
        c.execute(f"UPDATE {table()} SET next_attempt_at=%s WHERE kind=%s AND task_id=%s",
                  (due, kind, identifier))
    return identifier


def close(c, row):
    c.execute(f"UPDATE {table()} SET state='succeeded',ended_at=now(),updated_at=now(),"
              f"lease_owner=NULL,lease_until=NULL WHERE kind=%s AND task_id=%s AND state IN {ACTIVE}",
              (row["kind"], row["task_id"]))


def repair(task_id, payload):
    from .resident.conversation_stream import get_repository
    from .state_store import get_lineage_data_store
    from .user_pending_questions import reindex
    from .user_pending_question_storage import record

    key = payload["key"]
    rows = reindex(*key, get_repository())

    def apply(c):
        task = current(c, REPAIR, key, writing=True)
        if task and task["task_id"] == task_id and store.owned_attempt(c, store.current_attempt()):
            record(c, rows)
            close(c, task)
    get_lineage_data_store().database.write(apply)


def cleanup(task_id, payload):
    from .lineage.effect_script_journal import cleanup as release
    return None if release(*payload["key"]) else 5


def expire_cleanup(task_id, payload, reason):
    if cleanup(task_id, payload):
        raise RuntimeError("Effect acknowledgement is still pending")


def register():
    from management_portal.resources.business_tasks import register as handler
    from .family.maintenance import run
    from .publication_tasks import expired
    handler(DUTY, run, expired)
    handler(NOTICE, lambda task_id, payload: 300, expired)
    handler(EFFECT, cleanup, expire_cleanup)
    handler(REPAIR, repair, lambda task_id, payload, reason: repair(task_id, payload))
