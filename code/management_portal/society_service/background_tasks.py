"""Transactional admission and lookup of Society's recoverable background work."""
from uuid import uuid4

from management_common.canonical_json import canonical_json
from management_common.tasks import store
from .publication_tasks import table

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
        store.record(c, kind, identifier, values={"next_attempt_at": due}, touch=False)
    return identifier


def close(c, row):
    store.record(c, row["kind"], row["task_id"], terminal="succeeded", match=store.Match(states=store.OPEN_STATES))


def repair(task_id, payload):
    from .resident.conversation_stream import get_repository
    from .state_store import get_lineage_data_store
    from .user_pending_questions import restore_source

    key = payload["key"]
    repository = get_repository()
    with repository.events.protocol_scope(key[0]):
        def apply(c):
            task = current(c, REPAIR, key, writing=True)
            if task and task["task_id"] == task_id and store.owned_attempt(c, store.current_attempt()):
                restore_source(c, *key, repository)
                close(c, task)
        get_lineage_data_store().database.write(apply)


def cleanup(task_id, payload):
    from .lineage.effect_script_journal import cleanup as release
    return None if release(*payload["key"]) else 5


def expire_cleanup(task_id, payload, reason):
    if cleanup(task_id, payload):
        raise RuntimeError("Effect acknowledgement is still pending")


def schedule_program(c, lineage_id):
    store.enqueue(c, kind=PROGRAM, task_id=uuid4().hex, subject=lineage_id, payload={"lineage_id": lineage_id})


def run_program(task_id, payload):
    from .lineage.domain import _program_polling_ports
    from .lineage.program_polling import poll_all_system_events
    lid = payload["lineage_id"]
    result = poll_all_system_events(ports=_program_polling_ports(), recovery_only=True, only_lineage=lid)
    if result.get("failure_samples"):
        raise RuntimeError(str(result["failure_samples"][0]["error"]))
    if lid in result.get("retry_lineage_ids", []):
        return 5


def resume_input(task_id, payload):
    from .resident.execution_domain import resume_resident_execution
    from .resident.record_domain import find_resident
    rid = payload["resident_id"]
    if find_resident(rid):
        result = resume_resident_execution(rid)
        if result.get("retry_at"):
            import time
            return max(1, result["retry_at"] - time.time())


def release_duty_slot(task_id, payload, reason=None):
    from .family.maintenance_store import release_slot
    from .state_store import get_lineage_data_store

    key = payload["key"]
    if key[-1] == "recovery":
        def release(connection):
            task = current(connection, DUTY, key, writing=True)
            if task and task["task_id"] == task_id:
                release_slot(connection, key)
        get_lineage_data_store().database.write(release)


def register():
    from management_common.tasks.runtime import register as handler
    from .family.maintenance import run
    from .publication_tasks import expired
    from .family.low_quota import deliver
    from .resident.quota_rejection import recover
    from .resident import deferred_restart, recovery_tasks
    handler(PROGRAM, run_program, expired)
    handler(RESUME, resume_input, expired)
    handler(RECOVERY, recovery_tasks.run, expired)
    handler(DEFERRED_RESTART, deferred_restart.run, expired)
    handler(QUOTA_REJECTION, recover, expired)
    handler(LOW_QUOTA, deliver, expired)
    handler(DUTY, run, release_duty_slot, on_cancel=release_duty_slot)
    handler(NOTICE, lambda task_id, payload: 300, expired)
    handler(EFFECT, cleanup, expire_cleanup)
    handler(REPAIR, repair, lambda task_id, payload, reason: repair(task_id, payload))
