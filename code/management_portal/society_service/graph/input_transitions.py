"""Apply mailbox and conversation changes to paths on the writer connection."""
from management_common.database.time import instant, iso_time

from . import path_storage as storage

TERMINAL = storage.TERMINAL


def _lock_missing_input(connection, resident_id, message_id):
    # An input can be registered before its first state row exists. Coordinate
    # that admission with a concurrent first INSERT, which a row lock cannot see.
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (storage.encode(["path-input", resident_id, message_id]),))


def _held_info(connection, resident_id, message_id):
    return bool(connection.execute(
        "SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s AND place='info'",
        (resident_id, message_id),
    ).fetchone())


def _apply_input_state(connection, identity, step_id, state, at, *, as_info=False):
    if as_info:
        state = "completed"
    if state not in TERMINAL and state != "running":
        return
    work = storage.work_in(connection, identity)
    step = work["steps"].get(step_id) if work else None
    if not step or step["status"] in storage.STEP_TERMINAL or step["status"] == state:
        return
    storage.transition_step(connection, step_id, status=state, at=iso_time(instant(at)),
                            result={"disposition": {"delivery": "info"}} if as_info else None)


def input_state_changed_in(connection, resident_id, message_id, state, at, *, step_id=None, held_info=None):
    """Project a committed input transition into every originating graph in this transaction."""
    if held_info is None and state == "queued":
        held_info = _held_info(connection, resident_id, message_id)
    as_info = state == "queued" and held_info
    if not as_info and state not in TERMINAL and state != "running":
        return
    _lock_missing_input(connection, resident_id, message_id)
    query = ("SELECT trigger_path_id,step_id FROM trigger_path_steps "
             "WHERE kind='resident' AND node_id=%s AND input_message_id=%s")
    params = [resident_id, message_id]
    if step_id is not None:
        query += " AND step_id=%s"
        params.append(step_id)
    rows = connection.execute(query + " ORDER BY trigger_path_id,step_id", params).fetchall()
    for row in rows:
        _apply_input_state(connection, row["trigger_path_id"], row["step_id"], state, at, as_info=as_info)
