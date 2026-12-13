"""Scanner callbacks for recoverable Society operations."""
import time

from management_common.tasks import store

from . import background_tasks as tasks
from .family.maintenance_store import release_slot
from .lineage import domain, effect_script_journal, program_polling
from .resident import conversation_stream, execution_domain, record_domain
from .state_store import get_lineage_data_store
from . import user_pending_questions


def repair(task_id, payload):
    key = payload["key"]
    repository = conversation_stream.get_repository()
    with repository.events.protocol_scope(key[0]):
        def apply(c):
            task = tasks.current(c, tasks.REPAIR, key, writing=True)
            if task and task["task_id"] == task_id and store.owned_attempt(c, store.current_attempt()):
                user_pending_questions.restore_source(c, *key, repository)
                tasks.close(c, task)
        get_lineage_data_store().database.write(apply)


def cleanup(task_id, payload):
    return None if effect_script_journal.cleanup(*payload["key"]) else 5


def expire_cleanup(task_id, payload, reason):
    if cleanup(task_id, payload):
        raise RuntimeError("Effect acknowledgement is still pending")


def run_program(task_id, payload):
    lid = payload["lineage_id"]
    result = program_polling.poll_all_system_events(ports=domain._program_polling_ports(), recovery_only=True, only_lineage=lid)
    if result.get("failure_samples"):
        raise RuntimeError(str(result["failure_samples"][0]["error"]))
    if lid in result.get("retry_lineage_ids", []):
        return 5


def resume_input(task_id, payload):
    rid = payload["resident_id"]
    if record_domain.find_resident(rid):
        result = execution_domain.resume_resident_execution(rid)
        if result.get("retry_at"):
            return max(1, result["retry_at"] - time.time())


def release_duty_slot(task_id, payload, reason=None):
    key = payload["key"]
    if key[-1] == "recovery":
        def release(connection):
            task = tasks.current(connection, tasks.DUTY, key, writing=True)
            if task and task["task_id"] == task_id:
                release_slot(connection, key)
        get_lineage_data_store().database.write(release)


def pending_notice(task_id, payload):
    return 300


def expire_repair(task_id, payload, reason):
    return repair(task_id, payload)
