"""Lineage read models: listings, the workbench view, monitor definitions, message counts and node metadata."""

from __future__ import annotations

from management_portal.hatg.slow_call_profile import track

from copy import deepcopy
from typing import Any, Mapping

from management_portal.permission_system.access.portal_access_control import get_portal_access_store

from .. import business_fact_views
from ..resident import access as resident_access
from . import read_cache as lineage_read_cache
from .program_runtime_projection import _program_invoke_wire_runtime_view, _program_event_source_runtime_view, _program_effect_runtime_view
from .values import _clone_json, _safe_actor, _text
from . import access_policy as lineage_access_policy, view_projection as lineage_view_projection
from .access_policy import actor_can_manage_lineages as _actor_can_manage_lineages
from .view_projection import node_resident_id as _node_resident_id
from ...identity import resource_ids as identity_contract; from . import execution_explanation as lineage_execution_explanation, program_addresses as lineage_program_addresses; from ..resident import catalog as resident_catalog, conversation_stream
from . import aggregate as lineage_aggregate
from ..domain_ports import resident_domain_port as resident_domain, resource_port
from . import state as lineage_state


# The Lineage buttons a listing reports in ``allows``; each needs only ``lineage_id`` under the default scheme.
LINEAGE_ACTIONS = ("UpdateLineage", "DeleteLineage", "CreateResident", "UpdateResident", "CreateWorkspaceHandoff")


def _project_canonical_resident_titles(
    lineage: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
) -> None:
    """Project each active Resident's canonical title and Provider into its node."""

    del snapshot
    nodes = [
        node
        for node in lineage.get("nodes") or []
        if isinstance(node, dict)
    ]
    records = lineage_state._resident_targets([_node_resident_id(node) for node in nodes])
    for node in nodes:
        record = records.get(_node_resident_id(node), {})
        title = _text(record.get("title"), 120)
        if title:
            node["title"] = title
            node["resident_title"] = title
        backend = _text(record.get("backend"), 40)
        if backend:
            node["backend"] = backend


def _lineage_summary(
    lineage: dict[str, Any],
    *,
    graph_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if graph_summary is None:
        statuses: dict[str, int] = {}
        for node in lineage.get("nodes") or []:
            status = str(node.get("status") or "idle")
            statuses[status] = statuses.get(status, 0) + 1
        graph_summary = {
            "lineage_node_ids": [
                _node_resident_id(node)
                for node in lineage.get("nodes") or []
                if isinstance(node, dict) and _node_resident_id(node)
            ],
            "node_count": len(lineage.get("nodes") or []),
            "edge_count": len(lineage.get("edges") or []),
            "active_seed_count": sum(
                1
                for seed in (lineage.get("program") or {}).get("components") or []
                if isinstance(seed, dict)
                and str(seed.get("kind") or "") == "seed"
                and str((seed.get("config") or {}).get("status") or "active") == "active"
            ),
            "statuses": statuses,
        }
    return {
        "lineage_id": str(lineage.get("lineage_id") or ""),
        **({"principal_hierarchy": _clone_json(lineage["principal_hierarchy"])} if "principal_hierarchy" in lineage else {}),
        "lineage_membership": lineage_state._lineage_membership(lineage),
        "project_id": _text(lineage.get("project_id"), 120),
        "title": str(lineage.get("title") or ""),
        "description": str(lineage.get("description") or ""),
        "leader_resident_id": str(lineage.get("leader_resident_id") or ""),
        **graph_summary,
        "revision": int(lineage.get("revision") or 0),
        "layout_revision": int(lineage.get("layout_revision") or 0),
        "runtime_revision": int(lineage.get("runtime_revision") or 0),
        "created_at": str(lineage.get("created_at") or ""),
        "created_by": str(lineage.get("created_by") or ""),
        "updated_at": str(lineage.get("updated_at") or ""),
        "graph_updated_at": str(
            lineage.get("graph_updated_at")
            or lineage.get("updated_at")
            or ""
        ),
        "layout_updated_at": str(lineage.get("layout_updated_at") or ""),
        "runtime_updated_at": str(lineage.get("runtime_updated_at") or ""),
    }


def get_lineage_program_resource_projection(
    lineage_id: str, suffix: str,
) -> dict[str, Any]:
    namespace, item_id = lineage_program_addresses.parse_program_resource_suffix(suffix)
    definition, _runtime = lineage_aggregate.lineage_catalog_store().get_state(lineage_id)
    _, _, item = lineage_program_addresses.find_program_resource(
        definition, suffix,
    )
    return {
        "schema": "tfi.lineage-program-resource",
        "resource_id": lineage_id,
        "namespace": namespace,
        "item_id": item_id,
        "revision": definition.get("revision", 0),
        "item": item,
    }


def get_family_resource_projection(resource_id: str) -> dict[str, Any]:
    identity_contract.validate_id(resource_id, "family")
    from ..family import storage as family_storage
    with lineage_aggregate.lineage_catalog_store().state_store.database.snapshot() as connection:
        records = family_storage.resource_records(connection, resource_ids=[resource_id])
    if not records:
        raise KeyError(resource_id)
    return {"schema": "tfi.family-resource", **records[0]}


def get_lineage_resource_projection(lineage_id: str) -> dict[str, Any]:
    clean_id = str(lineage_id or "").strip()
    lineage = lineage_aggregate.read_lineage_state(clean_id)
    return lineage_view_projection.resource_projection(
        clean_id, lineage, lineage_state._lineage_membership(lineage)
    )


def _lineage_read_fingerprint(lineage: dict[str, Any]) -> tuple[tuple[str, int, int], ...]:
    return lineage_read_cache.definition_fingerprint(
        lineage,
        seed_folder=lineage_state._seed_folder,
        node_resident_id=_node_resident_id,
    )


def _lineage_read_cache_key(lineage_id: str, actor: str) -> tuple[str, str, str]:
    return lineage_read_cache.cache_key(lineage_aggregate.DATA_ROOT, lineage_id, actor)


def _lineage_snapshot_for_read(
    lineage_id: str,
    actor: str,
) -> dict[str, Any]:
    """Capture canonical Lineage facts and add the authenticated read projection."""

    actor_id = _safe_actor(actor)
    lineage = lineage_aggregate.read_lineage_state(lineage_id)
    lineage = business_fact_views.canonical_view(
        lineage,
        resource_id=lineage_id,
        actor=actor_id,
    )
    lineage_state._ensure_visible(lineage, actor_id)
    return lineage


def get_lineage_definition_for_analysis(lineage_id: str, actor: str) -> dict[str, Any]:
    """Return an authorized definition without building the runtime UI view."""

    return _lineage_snapshot_for_read(lineage_id, actor)


def _read_projection_ports() -> lineage_read_cache.ReadProjectionPorts:
    return lineage_read_cache.ReadProjectionPorts(
        safe_actor=_safe_actor,
        snapshot_for_read=_lineage_snapshot_for_read,
        cache_key=_lineage_read_cache_key,
        fingerprint=_lineage_read_fingerprint,
        cache=lineage_state._LINEAGE_READ_CACHE,
        clone_json=_clone_json,
        project_titles=_project_canonical_resident_titles,
        verified_view=lineage_state._verified_lineage_view,
    )


def _current_lineage_view_for_read(lineage_id: str, actor: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return lineage_read_cache.current_lineage_view_for_read(lineage_id, actor, ports=_read_projection_ports())


def _visible_lineages(actor_id: str, hydrated: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not _actor_can_manage_lineages(actor_id):
        return []
    from management_portal import permission_system
    candidates = [row for row in hydrated
                  if lineage_access_policy.personal_scope_allows(row, actor_id, operation="read")]
    decisions = permission_system.allows_calls(actor_id, "GetLineage", [
        {"lineage_id": row["lineage_id"]} for row in candidates
    ])
    return [row for row, allowed in zip(candidates, decisions, strict=True) if allowed]


def get_scope_members(actor: str, scope_id: str, *, selected_ids: list[str] | None = None,
                      mode: str = "resource") -> dict[str, Any]:
    """List direct members or resolve a selection, using the same view for preview and commit."""
    actor_id = _safe_actor(actor)
    catalog = lineage_aggregate.lineage_catalog_store()
    selecting = selected_ids is not None
    selected = set(selected_ids or ())
    if mode not in ("resource", "holder") or any(not key.strip() for key in selected):
        raise ValueError("成员选择无效")

    def residents(lineages):
        # Structural references can repeat across Lineages. A visible graph
        # alone does not authorize publishing each Resident's identity.
        if not lineages:
            return []
        graphs = catalog.listing_graph_summaries(lineages)
        ids = sorted({rid for graph in graphs.values() for rid in graph["lineage_node_ids"]})
        records = resident_catalog.get_catalog().get_identity_records(ids)
        ready = (row for row in records if resident_catalog.registration_ready(row))
        return [{"id": row["resident_id"], "title": row.get("title") or row["resident_id"],
                 "meta": row.get("backend") or ""}
                for row in resident_access.readable_records(ready, actor_id)]

    if identity_contract.is_valid_id(scope_id, "lineage"):
        if not _visible_lineages(actor_id, catalog.listing_records([scope_id])):
            raise KeyError("Lineage 不存在或不可访问")
        kind = "resident"
        members = residents([scope_id])
    else:
        from management_portal import permission_system
        if (not permission_system.allows(actor_id, "GetProject", {"project_id": scope_id})
                or resource_port.get(scope_id, actor=actor_id).get("resource_type") != "project"):
            raise KeyError("Project 不存在或不可访问")
        kind = "lineage"
        rows = _visible_lineages(actor_id, catalog.team_records([scope_id]))
        members = [{"id": row["lineage_id"], "title": row.get("title") or row["lineage_id"]}
                   for row in rows]
    if not selecting:
        return {"member_kind": kind, "members": sorted(members, key=lambda row: (row["title"].casefold(), row["id"]))}
    if not selected.issubset(row["id"] for row in members):
        raise ValueError("所选成员已变化或不可见，请刷新后重选。")
    if mode == "holder" and kind == "lineage":
        return {"target_ids": sorted(row["id"] for row in residents(sorted(selected)))}
    return {"target_ids": sorted(selected)}


@track("lineage", "GetResidentSidebar", scope="lineage_catalog")
def list_lineages(actor: str, *, team_lineage_ids: list[str] | None = None) -> dict[str, Any]:
    actor_id = _safe_actor(actor)
    catalog = lineage_aggregate.lineage_catalog_store()
    if team_lineage_ids is not None:
        if not isinstance(team_lineage_ids, list) or any(
            not isinstance(lid, str) or not lid.strip() for lid in team_lineage_ids
        ):
            raise ValueError("team_lineage_ids must contain nonempty Lineage IDs")
        selected = list(dict.fromkeys(lid.strip() for lid in team_lineage_ids))
        if not selected:
            return {"schema_version": lineage_state.SCHEMA_VERSION, "lineages": []}
        records = [
            row for start in range(0, len(selected), 128)
            for row in catalog.listing_records(selected[start:start + 128])
        ]
    else:
        records = catalog.listing_records()
    hydrated = business_fact_views.canonical_views(
        records,
        id_field="lineage_id",
        actor=actor_id,
    )
    visible = _visible_lineages(actor_id, hydrated)
    targets = lineage_access_policy.navigation_leaders(catalog, visible, actor_id)
    if team_lineage_ids is not None:
        # Cards only display a team name, leader and live member count. Read
        # counts after authorization, without retrieving members or edit grants.
        counts = catalog.resident_counts([row["lineage_id"] for row in visible])
        return {"schema_version": lineage_state.SCHEMA_VERSION, "lineages": [
            {"lineage_id": row["lineage_id"], "title": str(row.get("title") or ""),
             "leader_resident_id": targets.get(row["lineage_id"], ""),
             "node_count": counts.get(row["lineage_id"], 0)}
            for row in visible
        ]}
    graph_summaries = catalog.listing_graph_summaries([
        str(payload["lineage_id"]) for payload in visible
    ])
    owners = {
        str(payload["lineage_id"]): payload.get("created_by") if lineage_access_policy.is_personal_lineage(payload) else ""
        for payload in visible
    }
    # Each button asks only its own instruction (decision_b820faf42218 §3.1).
    passing = {name: lineage_access_policy.changeable_ids(actor_id, owners, name, "lineage_id") for name in LINEAGE_ACTIONS}
    lineages = [
        {**_lineage_summary(payload, graph_summary=graph_summaries[str(payload["lineage_id"])]),
         "leader_resident_id": targets.get(payload["lineage_id"], ""),
         "allows": {name: str(payload["lineage_id"]) in ids for name, ids in passing.items()}}
        for payload in visible
    ]
    lineages.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return {"schema_version": lineage_state.SCHEMA_VERSION, "lineages": lineages}


# Read by the Resident Context service over the SocietyService socket.


def list_resident_discovery_catalog(actor: str) -> dict[str, Any]:
    """Return active registered Residents that can take work to an indexer."""

    actor_id = _safe_actor(actor)
    if not get_portal_access_store().is_service_actor(actor_id):
        raise PermissionError("Resident Discovery catalog requires a service actor")
    return {
        "schema": "tfi.resident-discovery-catalog",
        "residents": resident_catalog.get_catalog().state_store.residents.discovery_records(),
    }


def list_removed_discovery_residents(actor: str, resident_ids: list[str]) -> dict[str, Any]:
    """Of ``resident_ids``, those whose removal is recorded.

    A Resident is removed once it or its Lineage is deleted, or no record of it
    remains. One only missing from the catalog because its Lineage could not
    be read is not removed.
    """

    actor_id = _safe_actor(actor)
    if not get_portal_access_store().is_service_actor(actor_id):
        raise PermissionError("Resident Discovery catalog requires a service actor")
    requested = sorted({str(item or "").strip() for item in resident_ids or [] if str(item or "").strip()})
    live = resident_catalog.get_catalog().state_store.live_resident_ids(requested)
    return {
        "schema": "tfi.resident-discovery-removed",
        "resident_ids": [resident_id for resident_id in requested if resident_id not in live],
    }


def list_lineage_human_notifications(
    actor: str,
    lineage_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Return actor-visible Lineage notification facts without UI metadata."""

    actor_id = _safe_actor(actor)
    requested = (
        {
            _text(lineage_id, 80).lower()
            for lineage_id in lineage_ids
            if _text(lineage_id, 80)
        }
        if lineage_ids is not None
        else None
    )
    from .human_notifications import list_actor_notifications

    definitions = list_actor_notifications(actor_id, requested)
    portal_level = [item for item in definitions if not item.get("lineage_id")]
    visible = business_fact_views.canonical_views(
        [item for item in definitions if item.get("lineage_id")],
        id_field="lineage_id",
        actor=actor_id,
    )
    result: list[dict[str, Any]] = []
    for lineage in [*visible, *portal_level]:
        lineage_id = str(lineage.get("lineage_id") or "").strip()
        notifications = lineage["notifications"]
        if notifications:
            result.append({
                "lineage_id": lineage_id,
                "title": str(lineage.get("title") or ""),
                "notifications": notifications,
            })
    return {"lineages": result}


def actor_lineage_access_records(
    actor: str,
    lineage_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return the Lineage membership facts authorized for one actor."""

    actor_id = _safe_actor(actor)
    catalog = lineage_aggregate.lineage_catalog_store()
    definitions = catalog.get_access_records(lineage_ids)
    records: list[dict[str, Any]] = []
    for lineage in _visible_lineages(actor_id, definitions):
        lineage_id = str(lineage.get("lineage_id") or "")
        node_ids = list(lineage.get("lineage_node_ids") or [])
        records.append({
            "lineage_id": lineage_id,
            "lineage_membership": lineage_state._lineage_membership(lineage),
            "project_id": _text(lineage.get("project_id"), 120),
            "lineage_node_ids": node_ids,
            "leader_resident_id": str(
                lineage.get("leader_resident_id") or ""
            ).strip(),
        })
    return records


def get_lineage_monitor_definition(lineage_id: str, actor: str) -> dict[str, Any]:
    """Read authorized flow definitions without assembling the workbench view."""

    actor_id = _safe_actor(actor)
    lineage = lineage_aggregate.read_lineage(lineage_id, actor=actor_id)
    lineage_state._ensure_visible(lineage, actor_id)
    program = lineage.get("program") or {}
    return {
        "lineage_id": lineage["lineage_id"],
        "title": lineage.get("title"),
        "revision": lineage.get("revision"),
        "nodes": [
            {"id": node.get("id"), "title": node.get("title")}
            for node in lineage.get("nodes") or [] if isinstance(node, dict)
        ],
        "program": deepcopy({
            "components": program.get("components") or [],
            "wires": program.get("wires") or [],
        }),
    }


def get_lineage_monitor_definitions(lineage_ids: list[str], actor: str) -> dict[str, Any]:
    """Read independent monitor definitions in one RPC/read-only snapshot."""

    actor_id = _safe_actor(actor)
    requested = list(dict.fromkeys(str(value).strip() for value in lineage_ids if str(value).strip()))
    definitions: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    if requested:
        # Existing canonical readers join this snapshot. Keep each Lineage's
        # access/deletion checks and isolate its domain validation errors.
        with lineage_aggregate.lineage_catalog_store().state_store.database.snapshot():
            for lineage_id in requested:
                try:
                    definitions[lineage_id] = get_lineage_monitor_definition(lineage_id, actor_id)
                except Exception as exc:  # noqa: BLE001 - independent read results
                    errors[lineage_id] = str(exc)
    return {"definitions": definitions, "lineage_errors": errors}


def _function_block_definition_projection(
    lineage: dict[str, Any], function_block_id: str, actor: str,
) -> dict[str, Any]:
    """Project one block and only the definition objects in its reference closure."""
    blocks = {
        str(item.get("id") or ""): item
        for item in lineage.get("function_blocks") or []
        if isinstance(item, dict) and item.get("id")
    }
    selected = blocks.get(function_block_id)
    if selected is None:
        raise KeyError(function_block_id)

    components = {
        str(item.get("id") or ""): item
        for item in ((lineage.get("program") or {}).get("components") or [])
        if isinstance(item, dict) and item.get("id")
    }
    wires = {
        str(item.get("id") or ""): item
        for item in ((lineage.get("program") or {}).get("wires") or [])
        if isinstance(item, dict) and item.get("id")
    }
    nodes = {
        str(item.get("id") or ""): item
        for item in lineage.get("nodes") or []
        if isinstance(item, dict) and item.get("id")
    }

    node_ids: set[str] = set()
    component_ids: set[str] = set()
    wire_ids: set[str] = set()
    pending_blocks = [function_block_id]
    visited_blocks: set[str] = set()
    pending_program: list[str] = []
    while pending_blocks:
        block_id = pending_blocks.pop()
        if block_id in visited_blocks:
            continue
        visited_blocks.add(block_id)
        block = blocks.get(block_id)
        if block is None:
            continue
        family = block.get("family") if isinstance(block.get("family"), dict) else {}
        node_ids.update(str(value) for value in (
            family.get("facade"), family.get("steward"), * (family.get("members") or []),
            (block.get("duty") or {}).get("holder_id") if isinstance(block.get("duty"), dict) else None,
        ) if value)
        for element in block.get("elements") or []:
            if not isinstance(element, dict) or not element.get("id"):
                continue
            object_id = str(element["id"])
            kind = str(element.get("kind") or "")
            if kind == "resident" or object_id in nodes:
                node_ids.add(object_id)
            elif kind == "function_block" or object_id in blocks:
                pending_blocks.append(object_id)
            elif kind == "wire" or object_id in wires:
                pending_program.append(object_id)
            elif kind == "component" or object_id in components:
                pending_program.append(object_id)

    # A selected wire brings its endpoint objects into the closure; endpoint
    # wires are followed recursively while component payload remains untouched.
    while pending_program:
        object_id = pending_program.pop()
        if object_id in wires:
            if object_id in wire_ids:
                continue
            wire_ids.add(object_id)
            wire = wires[object_id]
            for endpoint in (wire.get("source"), wire.get("target")):
                endpoint_id = str(endpoint or "")
                if endpoint_id in components or endpoint_id in wires:
                    pending_program.append(endpoint_id)
        elif object_id in components:
            component_ids.add(object_id)

    visible_nodes = [deepcopy(nodes[item]) for item in sorted(node_ids) if item in nodes]
    if (lineage.get("principal_hierarchy") or {}).get("level") == "project" and visible_nodes:
        from management_common.principal.principal_core import is_user_or_resident
        from ..principal_hierarchy import project_node_access
        from ..resident import catalog as resident_catalog
        project_node_access(
            {"lineage_id": lineage.get("lineage_id"),
             "principal_hierarchy": lineage.get("principal_hierarchy"), "nodes": visible_nodes},
            resident_catalog.get_catalog().get_usage_memberships([item["id"] for item in visible_nodes]),
            lambda _identifier: is_user_or_resident(actor),
        )

    program = lineage.get("program") if isinstance(lineage.get("program"), dict) else {}
    return {
        "lineage_id": str(lineage.get("lineage_id") or ""),
        "revision": int(lineage.get("revision") or 0),
        "function_blocks": [deepcopy(selected)],
        "nodes": visible_nodes,
        "program": {
            "components": [deepcopy(components[item]) for item in sorted(component_ids)],
            "wires": [deepcopy(wires[item]) for item in sorted(wire_ids)],
        },
    }


def get_lineage_slice(lineage_id: str, actor: str, *, wire_ids: list[str] | None,
                      node_ids: list[str] | None = None, resident_menu_id: str | None = None) -> dict[str, Any]:
    """Read a narrow authorized definition and its revision from one snapshot."""
    from management_common.principal.principal_core import is_user_or_resident
    from ..graph import graph_storage
    from ..principal_hierarchy import project_node_access

    actor_id = _safe_actor(actor)
    state_store = lineage_aggregate.lineage_catalog_store().state_store
    summary_fields = (
        ", l.title, l.is_project_entry AS is_project_entry"
        if wire_ids is None else ""
    )
    if resident_menu_id is not None:
        summary_fields += ", l.project_id, l.leader_resident_id"
    with state_store.database.snapshot() as connection:
        row = connection.execute(
            f"""SELECT l.lineage_id,l.revision,l.created_by,l.lineage_membership{summary_fields}
                FROM lineages l WHERE l.lineage_id=%s""", (lineage_id,),
        ).fetchone()
        if row is None:
            raise KeyError(lineage_id)
        lineage_state._ensure_visible(dict(row), actor_id)
        result = {"lineage_id": lineage_id, "revision": row["revision"]}
        if wire_ids is not None:
            return {**result, "program": {"wires": graph_storage.selected_wires(connection, lineage_id, wire_ids)}}
        if resident_menu_id is not None:
            from ..family import storage as family_storage

            blocks = family_storage.resident_menu_blocks(connection, lineage_id, resident_menu_id)
            node_ids = [resident_menu_id] + [b["family"]["router"] for b in blocks if b["family"].get("router")]
        residents = graph_storage.resident_summary_rows(connection, lineage_id, node_ids)
        private = [dict(item) for item in residents if item["personal_owner_id"]]
        if private:
            readable = {item["resident_id"] for item in resident_access.readable_records(private, actor_id)}
            residents = [item for item in residents if not item["personal_owner_id"] or item["resident_id"] in readable]
        if resident_menu_id is not None:
            if not any(item["resident_id"] == resident_menu_id and item["lineage_id"] == lineage_id for item in residents):
                raise KeyError("Resident not found in Lineage")
            result.update(project_id=row["project_id"], leader_resident_id=row["leader_resident_id"])
            result.update(graph_storage.resident_menu_facts(connection, lineage_id, resident_menu_id))
            result["function_blocks"].extend(blocks)
        result.update(title=row["title"], nodes=[{"id": item["resident_id"], "title": item["title"]} for item in residents])
        if row["is_project_entry"]:
            view = {**result, "principal_hierarchy": {"level": "project"}}
            project_node_access(view, residents, lambda _identifier: is_user_or_resident(actor_id))
        return result


def get_lineage(
    lineage_id: str, actor: str, function_block_id: str | None = None,
) -> dict[str, Any]:
    if function_block_id is not None:
        # One authorized canonical snapshot; deliberately skip live runtime,
        # handoff, diagnostics and seed-title assembly for a block read.
        lineage = _lineage_snapshot_for_read(lineage_id, actor)
        return _function_block_definition_projection(
            lineage, str(function_block_id).strip(), _safe_actor(actor),
        )
    _lineage, view = _current_lineage_view_for_read(
        lineage_id,
        actor,
    )
    invoke_runtime = _program_invoke_wire_runtime_view(view)
    from .program_runtime import traversal_counts
    groups = {w["config"]["traversal_group"] for w in view.get("program", {}).get("wires", [])
              if w.get("config", {}).get("traversal_group")}
    if groups:
        view["loop_traversals"] = traversal_counts(lineage_id, groups)
    view["program_invoke_wire_runtime"] = invoke_runtime
    event_runtime = _program_event_source_runtime_view(view)
    view["program_event_source_runtime"] = event_runtime
    # Live User availability is independent of the cached definition revision.
    from .program_runtime_projection import event_source_diagnostics
    view.setdefault("program_diagnostics", []).extend(event_source_diagnostics(event_runtime))
    view["program_effect_runtime"] = _program_effect_runtime_view(view)
    view["program_execution_explanations"] = (
        lineage_execution_explanation.explain_program(
            view,
            event_source_runtime=event_runtime,
            invoke_wire_runtime=invoke_runtime,
        )
    )
    view["refresh_signature"] = lineage_read_cache.definition_refresh_signature(view)
    return view


def _lineage_node_session_key(
    node: dict[str, Any],
) -> str:
    return str(node.get("id") or "")


def get_node_message_counts(lineage_id: str, actor: str) -> dict[str, Any]:
    actor_id = _safe_actor(actor)
    lineage = get_lineage_slice(lineage_id, actor_id, wire_ids=None)
    resident_ids = [node["id"] for node in lineage["nodes"]]
    cursors = conversation_stream.get_repository().cursors(resident_ids)
    fingerprint = (
        lineage["revision"],
        tuple((resident_id, cursors.get(resident_id, 0)) for resident_id in resident_ids),
    )
    cache_key = _lineage_read_cache_key(lineage_id, actor_id)
    payload = lineage_state._LINEAGE_READ_CACHE.load(
        "message_counts", cache_key, fingerprint,
        lambda: _build_node_message_counts_payload(lineage_id, actor_id, lineage),
    )
    return _clone_json(payload)


def _build_node_message_counts_payload(
    lineage_id: str,
    actor_id: str,
    lineage: dict[str, Any],
) -> dict[str, Any]:
    resident_ids = [node["id"] for node in lineage["nodes"]]
    counts = resident_domain.get_resident_user_message_counts(resident_ids, actor_id)
    pressures = resident_domain.get_resident_context_pressures(resident_ids, actor_id)
    sessions = [{
        "resident_id": resident_id,
        "user_message_count": max(0, int(counts.get(resident_id) or 0)),
        "available": resident_id in counts,
        "context_pressure": _clone_json(pressures.get(resident_id) or {}),
    } for resident_id in resident_ids]
    return {
        "schema_version": lineage_state.SCHEMA_VERSION,
        "lineage_id": str(lineage.get("lineage_id") or lineage_id),
        "sessions": sessions,
    }


def get_lineage_node_metadata(
    lineage_id: str,
    resident_id: str,
    actor: str,
) -> dict[str, Any]:
    """Authorize and return the lightweight session projection for one node."""

    actor_id = _safe_actor(actor)
    target_id = _text(resident_id, 80).lower()
    try:
        # Node membership belongs to the immutable Lineage definition.  A
        # committed PostgreSQL read is sufficient and must not queue behind an
        # unrelated aggregate writer or materialize runtime state.
        lineage = lineage_aggregate.lineage_catalog_store().get(lineage_id)
    except KeyError:
        raise KeyError("Lineage not found") from None
    node = next(
        (
            item
            for item in lineage.get("nodes") or []
            if isinstance(item, dict)
            and str(item.get("id") or "") == target_id
        ),
        None,
    )
    if node is None:
        raise KeyError("Lineage node not found")
    if not target_id:
        raise ValueError("Lineage node is not bound to a Resident session")

    # The visibility check may call ResourceService; its socket must not
    # extend the lifetime of the Lineage aggregate lock.
    lineage_state._ensure_visible(lineage, actor_id)


    detail = resident_domain.get_lineage_node_metadata(
        target_id,
        actor_id,
    )
    detail["lineage_id"] = lineage_id
    detail["lineage_resident_id"] = target_id
    return detail
