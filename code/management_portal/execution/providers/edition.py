"""Provider declaration selected by the installed runtime edition."""
from dataclasses import replace

from .declarations import DECLARATIONS, DEFAULT_DECLARATIONS
from .session_features import session_features_enabled


_PREVIOUS = {
    name: replace(spec, session_commands=(), **spec.previous_session_settings)
    for name, spec in DEFAULT_DECLARATIONS.items()
}


def active_declaration(name):
    definition = DECLARATIONS.get(name)
    if definition is None or definition is not DEFAULT_DECLARATIONS.get(name) or session_features_enabled(name):
        return definition
    return _PREVIOUS[name]
