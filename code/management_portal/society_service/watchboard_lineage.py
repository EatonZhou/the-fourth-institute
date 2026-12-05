"""Read-only Watchboard projection over a Lineage definition.

The components a Resident's Watchboard installed and their identities.  The
installation plan built from them is ``resident_watchboard_domain.installation_plan``.
No Watchboard-specific mutation or runtime is owned here.
"""
from __future__ import annotations

import hashlib

from .lineage import aggregate as lineage_aggregate


def root(record):
    from .resident import record_domain as resident_record_domain
    return resident_record_domain.resident_owned_workspace_path(record) / "watchboard"


def prefix(record):
    return "watchboard." + str(record["resident_id"]) + "."


def definition(record):
    from .resident import lineage as resident_lineage
    lineage_id = resident_lineage.lineage_id(record)
    if not lineage_id:
        return {"revision": 0, "program": {}}
    cache_key = "watchboard-definition:" + lineage_id
    cached = resident_lineage.cached_access_projection(cache_key)
    if cached is not None:
        return cached
    graph = lineage_aggregate.lineage_catalog_store().get_state(lineage_id)[0]
    resident_lineage.remember_access_projection(cache_key, graph)
    return graph


def components(record, graph=None):
    program = (graph if graph is not None else definition(record)).get("program") or {}
    return [item for item in program.get("components", [])
            if str(item.get("client_key") or "").startswith(prefix(record))]


def view_component(record, graph=None):
    """The installation anchor has no execution wires, but belongs to this Resident."""
    return next((item for item in components(record, graph)
                 if item.get("client_key") == prefix(record) + "view"), None)


def installed(record):
    return view_component(record) is not None


def component_id(record, kind, key, revision):
    # Removed objects retain their IDs in the deletion ledger. Each installation gets
    # identities scoped to the definition revision used by its guarded plan.
    token = hashlib.sha256((prefix(record) + str(revision) + ":" + key).encode()).hexdigest()[:20]
    return kind + "_" + token


def command_ids(record, command, graph=None):
    key = "command." + hashlib.sha256(command.encode()).hexdigest()[:20]
    current = {item.get("client_key"): item["id"] for item in components(record, graph)}
    return {"event_source_id": current.get(prefix(record) + key + ".trigger", ""),
            "effect_id": current.get(prefix(record) + key + ".effect", ""), "key": key}
