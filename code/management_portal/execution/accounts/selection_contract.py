"""Account selection configuration values, independent of routing and storage."""
from __future__ import annotations


def mode(value: object = "auto") -> str:
    if not isinstance(value, str) or value not in {"auto", "fixed"}:
        raise ValueError("account_selection must be auto or fixed")
    return str(value)


# The first switch keeps its original key so explicit opt-ins survive upgrades.
QUOTA_SETTINGS = ("auto_switch_on_quota", "emergency_switch_on_quota", "switch_on_quota_close", "emergency_switch_order",
                 "quota_alert_percent", "quota_candidate_percent", "quota_account_order", "quota_model_order")


def quota_updates(data):
    from .migration_types import validate_priority
    result = {}
    for key in ("auto_switch_on_quota", "emergency_switch_on_quota", "switch_on_quota_close"):
        if key in data:
            if type(data[key]) is not bool:
                raise ValueError(f"{key} must be a boolean")
            result[key] = data[key]
    if "emergency_switch_order" in data:
        result["emergency_switch_order"] = validate_priority(data["emergency_switch_order"])
    for key in ("quota_alert_percent", "quota_candidate_percent"):
        if key in data:
            value = data[key]
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError(f"{key} must be an integer between 0 and 100")
            result[key] = value
    if "quota_account_order" in data:
        ids = data["quota_account_order"]
        if (not isinstance(ids, list) or any(not isinstance(i, str) or not i.strip() for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("quota_account_order must contain unique account IDs")
        result["quota_account_order"] = list(ids)
    if "quota_model_order" in data:
        rows = data["quota_model_order"]
        if not isinstance(rows, list) or any(
                not isinstance(row, dict) or set(row) - {"kind", "model", "enabled"}
                or not isinstance(row.get("kind"), str) or type(row.get("enabled", True)) is not bool
                or not isinstance(row.get("model"), str) for row in rows):
            raise ValueError("quota_model_order requires kind and model")
        validate_priority(list(dict.fromkeys(row["kind"] for row in rows)))
        if len({(row["kind"], row["model"]) for row in rows}) != len(rows):
            raise ValueError("quota_model_order contains a duplicate kind/model pair")
        result["quota_model_order"] = [dict(row) for row in rows]
    return result


def initial_quota_policy():
    return {"auto_switch_on_quota": True, "switch_on_quota_close": False, "emergency_switch_on_quota": False, "emergency_switch_order": [],
            "quota_alert_percent": 3, "quota_candidate_percent": 15, "quota_account_order": [], "quota_model_order": []}
