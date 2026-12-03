"""A fresh Resident turn keeps one Provider binding for the lifetime of its input."""


def input_binding_id(resident_id: str, message_id: str) -> str:
    if not resident_id or not message_id:
        raise ValueError("An input binding requires its Resident and message")
    return f"input:{resident_id}:{message_id}"


def input_accepts_binding(connection, binding_id: str) -> bool:
    """Serialize a worker's last session update with the input terminal receipt."""
    if not binding_id.startswith("input:resident_"):
        return True
    row = connection.execute(
        "SELECT 1 FROM agent_operations WHERE operation_id=%s AND kind='open_input_binding' FOR SHARE",
        ("open_binding:" + binding_id,),
    ).fetchone()
    return row is not None
