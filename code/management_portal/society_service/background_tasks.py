"""Transactional admission and lookup of Society's recoverable background work."""
from uuid import uuid4

from management_common.canonical_json import canonical_json
from management_common.tasks import store
from management_common.tasks.schema import task_table as table

RESUME = "society.resume_input"
PROGRAM = "society.resume_program"
DEFERRED_RESTART = "society.deferred_restart"
RECOVERY = "society.input_recovery"
QUOTA_REJECTION = "society.quota_rejection"
LOW_QUOTA = "society.family_low_quota"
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
    # Include the leading column of the active-task index. A long-lived
    # subject can have arbitrarily many completed tasks with this key.
    return c.execute(
        f"SELECT * FROM {table()} WHERE owner_service='SocietyService' AND kind=%s "
        "AND subject=%s AND payload->'key'=%s::jsonb "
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
        store.record(c, kind, identifier, values={"next_attempt_at": due}, touch=False)
    return identifier


def close(c, row):
    store.record(c, row["kind"], row["task_id"], terminal="succeeded", match=store.Match(states=store.OPEN_STATES))


def schedule_program(c, lineage_id):
    store.enqueue(c, kind=PROGRAM, task_id=uuid4().hex, subject=lineage_id, payload={"lineage_id": lineage_id})
