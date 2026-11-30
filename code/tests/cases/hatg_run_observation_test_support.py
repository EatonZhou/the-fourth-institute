"""Shared test fixtures for hatg run observation."""

import secrets
from management_portal.society_service import trigger_paths as paths


AT = "2026-10-14T00:00:00Z"


def lineage():
    return "lineage_" + secrets.token_hex(6)


def occurrence(lid, index=0):
    event = {"id": f"event_{index}", "type": "manual.triggered", "occurred_at": AT, "payload": {}}
    identity = paths.begin_event(lid, "source", event, cause_kind="input", cause_id=f"input_{index}")
    event["payload"]["trigger_path_id"] = identity
    return identity, event
