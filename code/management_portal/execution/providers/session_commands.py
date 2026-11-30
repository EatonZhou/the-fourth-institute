"""Validate an active bound-session command before invoking its native adapter."""
from .catalog import AGENT_PROVIDERS


def execute(provider, command, argument, session_id, route, cwd, identity, *, runtime_settings=None):
    definition = AGENT_PROVIDERS.get(provider)
    if definition is None or command not in definition.session_commands:
        raise ValueError("Unsupported native session command")
    if command in {"archive", "unarchive", "checkpoints", "diff", "unrevert"} and argument:
        raise ValueError(f"/{command} 不接受参数")
    if command in {"rename", "rewind", "revert"} and not argument:
        raise ValueError(f"/{command} 需要一个参数")
    params = {"session_id": session_id, "cwd": cwd, "provider_profile": route, "resident_environment": identity}
    return definition.runtime_adapter().bound_session_command(command, argument, params, runtime_settings or {})
