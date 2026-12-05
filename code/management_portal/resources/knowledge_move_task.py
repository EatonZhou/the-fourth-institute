"""Private recovery checkpoints and public receipts for synchronous knowledge moves."""
from management_common.location_records import located_record, stored_record
from management_common.tasks import store
from management_portal.hatg.kernel import current_instruction_id

KIND = "resource.knowledge_move"


def read(connection, key):
    task = store.read_task(connection, KIND, key)
    return located_record(task["payload"]["journal"]) if task else None


def save(connection, journal, *, instruction_id=None):
    key = journal["key"]
    actor = journal["request"]["actor"]
    document = stored_record(journal)
    existing = store.locked_task(connection, KIND, key)
    if existing is None:
        store.enqueue(connection, kind=KIND, task_id=key, actor=actor, payload={"journal": document})
    elif existing["actor"] != actor or existing["payload"]["journal"]["request"] != document["request"]:
        raise ValueError("Knowledge move task conflicts with original request")
    phases = [item["phase"] for item in journal["plans"]]
    finished = all(phase == "cleaned" for phase in phases) and journal["projected"]
    terminal = "succeeded" if finished else "failed" if "aborted" in phases else None
    receipt = {"operation_id": journal["operation_id"]}
    instruction = current_instruction_id() if instruction_id is None else instruction_id
    if instruction and not (existing and existing["result_ref"].get("instruction_id")):
        receipt["instruction_id"] = instruction
    store.record(connection, KIND, key, values={"payload": {"journal": document},
                 "progress": {"phases": phases, "projected": journal["projected"]}},
                 merge={"result_ref": receipt}, terminal=terminal)
