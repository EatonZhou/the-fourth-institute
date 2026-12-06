"""A fresh Resident turn keeps one Provider binding for the lifetime of its input."""


def input_binding_id(resident_id: str, message_id: str) -> str:
    if not resident_id or not message_id:
        raise ValueError("An input binding requires its Resident and message")
    return f"input:{resident_id}:{message_id}"


def is_input_scoped_turn(request) -> bool:
    """A fresh Resident input may resume its own binding until the input terminates."""
    if request.session.mode != "persistent" or (request.service_type, request.operation) != ("agent_session", "turn"):
        return False
    metadata = request.metadata
    message_id = metadata.get("user_message_id")
    return bool(request.agent_id and isinstance(message_id, str) and message_id
                and metadata.get("business_type") == "resident" and metadata.get("resident_id") == request.agent_id
                and request.session.binding_id == input_binding_id(request.agent_id, message_id)
                and not request.session.context_source_binding_id and not metadata.get("fork_context_input"))


def input_accepts_binding(connection, binding_id: str) -> bool:
    """Serialize a worker's last session update with the input terminal receipt."""
    if not binding_id.startswith("input:resident_"):
        return True
    row = connection.execute(
        "SELECT 1 FROM agent_operations WHERE operation_id=%s AND kind='open_input_binding' FOR SHARE",
        ("open_binding:" + binding_id,),
    ).fetchone()
    return row is not None
