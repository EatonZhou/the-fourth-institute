"""Terminal outcomes shared by execution and the input that owns it."""

_OUTCOMES = ("completed", "failed", "cancelled")
TERMINAL_STATUSES = frozenset(_OUTCOMES)

# Constant SQL literals keep terminal-row predicates usable by partial indexes.
TERMINAL_STATUS_SQL = "(" + ", ".join(f"'{status}'" for status in _OUTCOMES) + ")"


def canonical_status_spelling(status: str) -> str:
    """Translate the alternate spelling at an external or stored-data boundary."""
    return "cancelled" if status == "canceled" else status
