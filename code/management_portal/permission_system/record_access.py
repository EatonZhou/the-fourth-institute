"""PAR checks on the specific record in addition to the instruction target.

The owner supplies the current persisted author or Family roles, never a
request assertion. These checks cannot override a denied target grant.
"""
from management_common.actor_identity import same_actor
from management_portal import permission_system


def matches_record(actor, principals, *, enabled=None):
    """Check the relation on a message, comment or summary (decision_600ae27b0538 §6)."""
    if not permission_system._signed_in(actor):
        return False
    return (any(principal and same_actor(actor, principal) for principal in principals)
            or not (permission_system.enforcement_enabled() if enabled is None else enabled))


def require_summary_writer(actor, principals):
    if not matches_record(actor, principals):
        raise PermissionError("无权写入此摘要")
