"""Session controls shipped with the selected native runtime edition."""
import os

from management_common.code_environment import provider_entry
from management_common.instance.manifest import current_instance

MARKER = "PORTAL_SESSION_CONTROLS"


def session_features_enabled(provider):
    if not os.environ.get("PORTAL_INSTANCE_ROOT"):
        return False
    from .catalog import AGENT_PROVIDERS

    definition = AGENT_PROVIDERS.declaration(provider)
    if definition is None or not definition.session_controls_entry:
        return False
    entry = provider_entry(definition.session_controls_entry, current_instance())
    if definition.session_controls_executable and not entry.is_dir():
        return (entry.resolve().parent / MARKER).is_file()
    return (entry / MARKER).is_file()
