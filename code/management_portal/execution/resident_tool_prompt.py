"""Session-scoped delivery of the current Resident tool documentation."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import logging

from management_portal.resources.registry_store import get_registry_store

LOGGER = logging.getLogger(__name__)
_COLLECTION = "resident_tool_prompt_receipts"


def _session_key(invocation, session_id, route=""):
    request = invocation.request
    identity = [request.metadata["resident_id"], request.provider,
                route or invocation.session.backend_route_id, session_id]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def attach(invocation):
    request = invocation.request
    assembly = request.runtime_options.get("resident_assembly") or {}
    if (not isinstance(assembly, dict) or not assembly or request.operation not in {"turn", "generate"}
            or not request.metadata.get("resident_id")):
        return invocation, None
    notes = {}
    for observation in assembly.get("observations", []):
        reason = observation.get("reason")
        if reason and reason not in {"assembled", "already_offered", "tools_list_received", "description_only"}:
            notes.setdefault(observation["ref"], set()).add(reason)

    definitions, fingerprints = {}, {}
    for definition in assembly.get("tool_definitions", []):
        ref = definition["resource_id"]
        data = {k: definition[k] for k in ("resource_id", "title", "description", "usage")}
        if ref in notes:
            data["mount_notes"] = sorted(notes[ref])
        definitions[ref] = data
        fingerprints[ref] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    sid = invocation.session.backend_session_id
    previous = {}
    if invocation.session.mode == "persistent" and sid and not invocation.is_new_backend_session:
        try:
            stored = get_registry_store().get(_COLLECTION, _session_key(invocation, sid))
            previous = (stored or {}).get("fingerprints", {})
        except Exception:
            LOGGER.warning("Tool documentation receipt unavailable")
    changed = [definitions[ref] for ref in sorted(definitions) if fingerprints[ref] != previous.get(ref)]
    removed = sorted(previous.keys() - definitions.keys())
    if not changed and not removed:
        return invocation, None
    body = json.dumps({"tools": changed, "removed_tool_refs": removed}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).replace("<", "\\u003c")
    material = "<resident-tool-definitions>\n" + body + "\n</resident-tool-definitions>"
    return replace(invocation, user_prompt=material + "\n\n" + invocation.user_prompt), (fingerprints, material)


def delivered(invocation, result, receipt):
    if (receipt is None or invocation.session.mode != "persistent"
            or not invocation.user_prompt.startswith(receipt[1] + "\n\n")):
        return
    session_id = result.backend_session_id or invocation.session.backend_session_id
    if session_id:
        try:
            with get_registry_store().writer(_COLLECTION) as writer:
                key = _session_key(invocation, session_id, result.backend_route_id)
                writer.put(_COLLECTION, key, {"fingerprints": receipt[0]})
        except Exception:
            LOGGER.warning("Could not record delivery of Resident tool documentation")
