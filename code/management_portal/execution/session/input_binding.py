"""A fresh Resident turn keeps one Provider binding for the lifetime of its input."""
from management_common.portal.database import _database_schema


def input_binding_id(resident_id: str, message_id: str) -> str:
    if not resident_id or not message_id:
        raise ValueError("An input binding requires its Resident and message")
    return f"input:{resident_id}:{message_id}"


def end_input_binding(connection, resident_id: str, message_id: str) -> None:
    schema = _database_schema("agent")
    connection.execute(
        f'DELETE FROM "{schema}".provider_bindings WHERE binding_id=%s',
        (input_binding_id(resident_id, message_id),),
    )


def input_accepts_binding(connection, binding_id: str) -> bool:
    """Serialize a worker's last session update with the input terminal receipt."""
    if not binding_id.startswith("input:resident_"):
        return True
    from management_common.terminal_status import TERMINAL_STATUSES

    _, resident_id, message_id = binding_id.split(":", 2)
    schema = _database_schema("lineage")
    row = connection.execute(
        f'SELECT state FROM "{schema}".conversation_input_states '
        'WHERE resident_id=%s AND message_id=%s FOR SHARE',
        (resident_id, message_id),
    ).fetchone()
    return row is not None and row["state"] not in TERMINAL_STATUSES
