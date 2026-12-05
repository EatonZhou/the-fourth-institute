"""The batch's graph commit receipt, pointing to independently observed workspace moves."""
from management_common.tasks import store

KIND = "society.lineage_move"


def save(connection, record, *, actor, instruction_id=""):
    key = record["operation_id"]
    store.enqueue(connection, kind=KIND, task_id=key, actor=actor, subject=record["target_lineage_id"],
                  payload={"move": record})
    receipt = {"operation_id": key}
    if instruction_id:
        receipt["instruction_id"] = instruction_id
    store.record(connection, KIND, key, terminal="succeeded", values={"result_ref": receipt})


def read(connection, operation_id):
    task = store.read_task(connection, KIND, operation_id)
    return task["payload"]["move"] if task else None
