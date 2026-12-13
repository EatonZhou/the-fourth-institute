"""Validate saved Workbench bindings against visible Lineages and workflow definitions."""
from __future__ import annotations

from management_common.feature_contributions import contribution
from management_portal.hatg import isa_client
from management_portal.hatg.contracts import InstructionError
from management_portal.permission_system.access.portal_access_control import is_active_user_or_resident

from .errors import ProjectionError
from .personal_bindings import shared_bindings


def members(graph: dict) -> dict[str, dict]:
    return {node.get("id"): node for node in graph.get("nodes", []) if str(node.get("id") or "").startswith("resident_")}


def _delivers_fixed_prompt(script: object) -> bool:
    """A functional entry's Effect: one DeliverMessage line with a non-empty fixed prompt."""

    from management_portal.society_service.lineage.effect_script import deliver_script_parts

    parts = deliver_script_parts(script) if isinstance(script, str) else None
    return bool(parts and parts[1].strip())


def validate_native_bindings(app: dict, actor: str, *, read_graph) -> dict:
    if "main" not in app["bindings"]:
        raise ProjectionError("projection.lineage_unbound", "此业务页面尚未确认主 Lineage；请先完成业务绑定迁移", 409)
    return with_binding_status(app, actor, read_graph=read_graph)


def with_binding_status(app: dict, actor: str, *, read_graph) -> dict:
    """The workbench with ``binding_issues`` of its bindings as they are now.

    A binding saved while valid can lose its Lineage or Residents later; the
    page and settings show that instead of an earlier "applied" state.
    """
    issues = []
    members_by_lineage = {}
    for alias, target in shared_bindings(app.get("bindings") or {}).items():
        try:
            lineage_id = target["lineage_id"]
            if lineage_id not in members_by_lineage:
                members_by_lineage[lineage_id] = members(read_graph(target, actor, nodes_only=True))
            available = members_by_lineage[lineage_id]
            for role, resident_id in target.get("residents", {}).items():
                if resident_id not in available:
                    # Non-Paper surfaces retain their established deletion
                    # semantics; Paper personal references have a separate owner.
                    if role.startswith('surface-chat:'):
                        try:
                            isa_client.call(actor, 'GetResident', {'resident_id': resident_id})
                        except InstructionError as error:
                            if error.code == 'instruction.not_found':
                                continue
                            raise
                    issues.append({"binding": alias, "role": role, "code": "projection.resident_unbound", "message": f"Resident 未绑定：{alias}/{role} → {resident_id}"})
        except ProjectionError as error:
            issues.append({"binding": alias, "code": error.code, "message": str(error)})
    result = {**app, "binding_issues": issues}
    if issues:
        result["binding_notice"] = f"{len(issues)} 项已声明绑定异常：" + "；".join(item["message"] for item in issues[:3])
    else:
        result.pop("binding_notice", None)
    return result


def workflow_definitions(name: str, role: str) -> list[dict]:
    if name == "studio":
        from .studio_credentials import FLOWS
        return [{"name": f"studio:{flow}", "title": title, "prompt": prompt}
                for flow, (title, prompt) in FLOWS.items()] if role == "designer" else []

    # A built-in workbench's feature declares its workflows; one left out of the package has none.
    definition = contribution(f"workbench.workflows.{name}")
    return definition(role) if definition else []


def activation_report(app: dict, actor: str, *, read_graph, is_active=is_active_user_or_resident) -> dict:
    app = {**app, 'bindings': shared_bindings(app['bindings'])}
    checked = validate_native_bindings(app, actor, read_graph=read_graph)
    issues = list(checked["binding_issues"])
    main = app["bindings"]["main"]
    graph = read_graph(main, actor)
    if not is_active(actor):
        raise PermissionError("启用业务入口需要有效的 User 或 Resident 身份")
    if app.get("published_revision") != app.get("revision"):
        issues.append({"code": "projection.binding_draft", "message": "当前绑定修改尚未发布"})
    roles = {}
    workflow_counts = {}
    for target in app["bindings"].values():
        for role, resident_id in target.get("residents", {}).items():
            workflow_counts[resident_id] = workflow_counts.get(resident_id, 0) + len(workflow_definitions(app.get("builtin", ""), role))
    for alias, target in app["bindings"].items():
        target_graph = graph if target["lineage_id"] == main["lineage_id"] else read_graph(target, actor)
        program = target_graph.get("program", {})
        sources = {item["id"] for item in program.get("components", [])
                   if item.get("kind") == "event_source" and item.get("config", {}).get("event_type") == "manual.triggered"}
        effects = {item["id"] for item in program.get("components", [])
                   if item.get("kind") == "effect" and _delivers_fixed_prompt(item.get("config", {}).get("script"))}
        wired_effects = {wire.get("target") for wire in program.get("wires", [])
                         if wire.get("kind") == "route" and wire.get("source") in sources and wire.get("target") in effects}
        resident_effects = {}
        for wire in program.get("wires", []):
            if wire.get("kind") == "target" and wire.get("source") in wired_effects:
                resident_effects.setdefault(wire.get("target"), set()).add(wire["source"])
        for role, resident_id in target.get("residents", {}).items():
            if role in roles:
                issues.append({"code": "projection.role_ambiguous", "role": role, "message": f"功能角色有多个绑定：{role}"})
            roles[role] = resident_id
            if role.startswith("member:"):
                issues.append({"code": "projection.member_role_unclassified", "role": role, "message": f"扫描成员尚未归类为业务角色：{role}；请核对真实业务职责后显式绑定"})
            if not role.startswith("system:") and target["lineage_id"] != main["lineage_id"]:
                issues.append({"code": "projection.business_role_outside_main", "role": role, "message": f"业务角色不属于主 Lineage：{alias}/{role}"})
            if role.startswith("system:") and target["lineage_id"] == main["lineage_id"]:
                issues.append({"code": "projection.system_role_in_business", "role": role, "message": f"基础能力必须由 Portal 职责登记指定：{role}"})
            if len(resident_effects.get(resident_id, set())) < workflow_counts[resident_id]:
                issues.append({"code": "projection.workflow_unbound", "role": role, "message": f"尚未完整绑定业务定义的 Event → 固定 prompt Effect → Resident 流程：{role}"})
    required = set()
    if app.get("builtin") == "paper":
        from management_portal.tools.application_targets import ApplicationUnconfigured
        from management_portal.tools.semantic_search_surfaces import search_binding
        required = set(contribution("workbench.paper_roles") or ())
        try:
            search_binding("paper")
        except (ApplicationUnconfigured, KeyError) as error:
            issues.append({"code": "projection.system_capability_unbound", "role": "search.paper",
                           "message": str(error)})
    elif app.get("builtin") == "studio":
        required = {"designer"}
    if not any(not role.startswith("system:") for role in roles):
        issues.append({"code": "projection.empty_business_team", "message": "主业务团队尚无已绑定的功能 Resident，不能启用空团队"})
    for role in sorted(required - roles.keys()):
        issues.append({"code": "projection.resident_unbound", "role": role, "message": f"尚未绑定功能 Resident：{role}"})
    return {"workbench_id": app["workbench_id"], "revision": app["revision"],
            "main_lineage_id": main["lineage_id"], "ready": not issues, "issues": issues}
