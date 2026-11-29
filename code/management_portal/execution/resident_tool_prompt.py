"""Session-scoped delivery of the current Resident tool documentation."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import logging

from management_portal.resources.registry_store import get_registry_store

LOGGER = logging.getLogger(__name__)
_COLLECTION = "resident_tool_prompt_receipts"


def _session_key(resident_id, provider, route, session_id):
    identity = [resident_id, provider, route, session_id]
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
        if reason and reason not in {"assembled", "already_offered", "mcp_server", "description_only"}:
            notes.setdefault(observation["ref"], set()).add(reason)

    definitions, fingerprints = {}, {}
    for definition in invocation.resident_tool_definitions:
        ref = definition["resource_id"]
        data = {k: definition[k] for k in ("resource_id", "name", "title", "description", "usage")}
        if ref in notes:
            data["mount_notes"] = sorted(notes[ref])
        definitions[ref] = data
        fingerprints[ref] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    sid = invocation.session.backend_session_id
    previous = {}
    generation = ""
    if invocation.session.mode == "persistent" and sid and not invocation.is_new_backend_session:
        try:
            key = _session_key(request.metadata["resident_id"], request.provider, invocation.session.backend_route_id, sid)
            stored = get_registry_store().get(_COLLECTION, key)
            generation = (stored or {}).get("generation", "")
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
    return replace(invocation, user_prompt=material + "\n\n" + invocation.user_prompt), (fingerprints, material, generation)


def delivered(invocation, result, receipt):
    if (receipt is None or invocation.session.mode != "persistent"
            or not invocation.user_prompt.startswith(receipt[1] + "\n\n")):
        return
    session_id = result.backend_session_id or invocation.session.backend_session_id
    if session_id:
        try:
            with get_registry_store().writer(_COLLECTION) as writer:
                key = _session_key(invocation.request.metadata["resident_id"], invocation.request.provider,
                                   result.backend_route_id or invocation.session.backend_route_id, session_id)
                current = writer.get(_COLLECTION, key) or {}
                if current.get("generation", "") == receipt[2]:
                    writer.put(_COLLECTION, key, {"fingerprints": receipt[0], "generation": receipt[2]})
        except Exception:
            LOGGER.warning("Could not record delivery of Resident tool documentation")


def compacted(resident_id, provider, route, session_id, segment_id):
    """Invalidate outstanding deliveries as well as the stored receipt."""
    key = _session_key(resident_id, provider, route, session_id)
    with get_registry_store().writer(_COLLECTION) as writer:
        writer.put(_COLLECTION, key, {"generation": segment_id})
