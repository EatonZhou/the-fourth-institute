"""Session-scoped interpretation of paid-credit consent."""
from __future__ import annotations


def override_allows(policies, binding, account_id, execution_id=""):
    """Scopes were checked against current observations and bindings when loaded."""
    policy = policies.get(binding) or {}
    if policy.get("enabled") is not True:
        return False
    scope = policy.get("credits_scope")
    if not scope:
        return (policy.get("threshold_scope") or {}).get("account_id") == account_id
    return (scope["account_id"] == account_id
                         and ("execution_id" not in scope or scope["execution_id"] == execution_id))
