"""Stage an ordered Resident publication in the admission transaction."""

from .. import publication_tasks as tasks
from ..domain_ports import resident_domain_port, resident_delivery_port


def stage(connection, resident_id, message_id, revision, terminal=None, actor="", *, immediate=True):
    if terminal is None:
        row = connection.execute(
            f"SELECT payload FROM {tasks.table()} WHERE kind=%s AND subject=%s AND state IN {tasks.ACTIVE} "
            "AND payload->>'message_id'=%s ORDER BY (payload->>'revision')::bigint DESC LIMIT 1",
            (tasks.DELIVERY, resident_id, message_id),
        ).fetchone()
        terminal = bool(row and row["payload"]["terminal_pending"])
    task_id = f"{resident_id}:{revision}:{message_id}"
    tasks.stage(
        connection,
        tasks.DELIVERY,
        task_id,
        {
            "resident_id": resident_id,
            "message_id": message_id,
            "revision": revision,
            "stream": "delivery:" + resident_id,
            "publication": "message:" + message_id if message_id else "state",
            "terminal_pending": terminal,
        },
        resident_id,
        actor,
        immediate=immediate,
    )
    return task_id


def enqueue(connection, resident_id, message_id, revision, actor="", *, fresh=False):
    """Only a newly accepted ID can skip inheriting a pending terminal publication."""
    if not message_id:
        raise ValueError("Delivery publication requires message_id")
    # A tail append publishes via the commit notification. An immediate claim
    # would compete with the scanner and cannot pass a running predecessor.
    stage(connection, resident_id, message_id, revision, False if fresh else None, actor, immediate=not fresh)
    resident_domain_port.record_accepted_input(connection, resident_id, message_id)


def enqueue_state(connection, resident_id, revision, actor="", *, immediate=True):
    return stage(connection, resident_id, "", revision, False, actor, immediate=immediate)


def enqueue_terminal(connection, resident_id, message_id, actor="", *, confirm=False):
    revision = connection.execute("SELECT nextval('resident_execution_revision') AS rev").fetchone()["rev"]
    task_id = stage(connection, resident_id, message_id, revision, True, actor, immediate=not confirm)
    if confirm:
        tasks.after_commit(lambda: tasks.run_inline(tasks.DELIVERY, task_id, resident_delivery_port.run))


def reopen(connection, resident_id, message_id):
    row = connection.execute(
        f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND subject=%s AND state IN {tasks.ACTIVE} "
        "AND payload->>'message_id'=%s AND payload->>'terminal_pending'='true'",
        (tasks.DELIVERY, resident_id, message_id),
    ).fetchone()
    if row:
        revision = connection.execute("SELECT nextval('resident_execution_revision') AS rev").fetchone()[
            "rev"
        ]
        stage(connection, resident_id, message_id, revision, False)
