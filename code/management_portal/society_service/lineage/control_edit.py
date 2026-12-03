"""Versioned edits of real decision nodes, using the ordinary Lineage graph transaction."""
from secrets import token_hex
from . import graph_edits
from .control_nodes import control_fields
from .member_staging import MemberStaging


def configure(lineage_id, node_id, mode, settings, actor, revision, *, authorize, title=None):
    if revision is None or mode not in {"effect", "resident"}:
        raise ValueError("切换需要读取时的 Lineage revision 及执行方式")

    def edit(body):
        components = body["program"]["components"]
        node = next((item for item in [*components, *body["nodes"]] if item["id"] == node_id), None)
        if not node or not node.get("control_kind"):
            raise ValueError("流控节点不存在")
        previous = "effect" if node.get("kind") == "effect" else "resident"
        marker = node["control_kind"]
        if not isinstance(settings, dict) or not isinstance(settings.get("program_script"), str) or not isinstance(settings.get("semantic_prompt"), str):
            raise ValueError("请提交 Effect 脚本与 Resident 提示词")
        metadata = control_fields({"control_kind":marker, "control_settings":settings}, mode)
        wires = [w for w in body["program"]["wires"] if node_id in (w["source"], w["target"])]
        owned = [b for b in body["function_blocks"] if any(e["id"] == node_id for e in b["elements"])]
        authorize(previous, mode, bool(wires), bool(owned))
        if previous == "resident":
            from ..resident import catalog as resident_catalog
            record = resident_catalog.get_catalog().get_many([node_id])
            if not record or record[0]["lineage_id"] != lineage_id:
                raise ValueError("请在此 Resident 所属的 Lineage 中编辑")
        if title is not None and (not isinstance(title, str) or not title.strip() or len(title.strip()) > 120):
            raise ValueError("节点名称应为 1 到 120 个字符")
        changing = previous != mode
        if changing and node.get("config", {}).get("script_draft"):
            raise ValueError("请先确认或取消候选脚本，再转换执行方式")
        if changing and any(w["kind"] != "route" for w in wires):
            raise ValueError("节点还有与执行类型绑定的连线，请先处理这些绑定")
        inputs = settings.get("input_count", 2 if marker in {"filter", "reducer"} else 1)
        if any(w["target"] == node_id and w.get("target_port", "").startswith("invoke:in_")
               and w["target_port"][10:].isdigit() and int(w["target_port"][10:]) > inputs for w in wires):
            raise ValueError("移除输入引脚前请先迁移其连线")
        branches = metadata["control_settings"]["branches"]
        if any(w["source"] == node_id and w.get("source_port", "").startswith("output:")
               and w["source_port"][7:] not in branches for w in wires):
            raise ValueError("移除出口前请先迁移其连线")
        target = node
        if changing:
            common = {**metadata, **{k:node[k] for k in ("title", "x", "y") if k in node}}
            if title is not None:
                common["title"] = title.strip()
            if mode == "resident":
                rid = members.add(body, node_id, common)
                target = next(n for n in body["nodes"] if n["id"] == rid)
                components.remove(node)
            else:
                # A Resident's conversation and workspace belong to the identity.
                # Only its decision role and route endpoints move to the new Effect.
                target = {**common, "id":"effect_" + token_hex(6), "kind":"effect"}
                if actor.startswith("resident_"):
                    target["created_by_principal_id"] = actor
                components.append(target)
                node.pop("control_kind")
                node.pop("control_settings", None)
            for block in owned:
                for element in block["elements"]:
                    if element["id"] == node_id:
                        element.update(id=target["id"], kind="component" if mode == "effect" else "resident")
        if marker in {"loop", "reducer"} and not metadata["control_settings"].get("group"):
            metadata["control_settings"]["group"] = node_id
        target.update(metadata)
        if title is not None:
            target["title"] = title.strip()
        if mode == "effect":
            config = target.setdefault("config", {})
            script = settings["program_script"]
            pending = config.get("script_draft")
            if pending or (not changing and config.get("script", "") != script and "description" in settings):
                config["script_draft"] = {**(pending or {}), "script": script,
                    "description": settings.get("description", (pending or {}).get("description", "")),
                    "confirm_by": settings.get("confirm_by", (pending or {}).get("confirm_by", "")),
                    "endpoints": (pending or config).get("endpoints", [])}
            else:
                config["script"] = script
        for block in owned:
            parameters = block.get("duty", {}).get("parameters", {})
            structure = parameters.get("family_structure")
            if not structure:
                continue
            local = next(e["key"] for e in block["elements"] if e["id"] == target["id"])
            old_list = structure["components" if previous == "effect" else "roles"]
            row = next((part for part in old_list if part["key"] == local), None)
            if row is None:
                raise ValueError("无法定位已施加职责中的判断节点")
            if changing:
                old_list.remove(row)
                row = {"key":local, "title":target.get("title", local)}
                structure["components" if mode == "effect" else "roles"].append(row)
            row.update(metadata)
            if title is not None:
                row["title"] = target["title"]
            if mode == "effect":
                row["kind"] = "effect"
                row["config"] = target["config"].copy()
                parameters.get("local_roles", {}).pop(local, None)
            else:
                row["from"] = "new"
                parameters.setdefault("local_roles", {})[local] = target["id"]
            if changing:
                for role in body["function_blocks"]:
                    generated = role.get("role", {}).get("generated", {})
                    if generated.get(local) == node_id:
                        del generated[local]
        for wire in wires:
            cfg = wire.setdefault("config", {}) if wire["kind"] == "route" else {}
            group = settings.get("group") or node_id
            if wire["source"] == node_id:
                wire["source"] = target["id"]
                if marker == "loop":
                    if wire.get("source_port") == "output:continue":
                        cfg.update(traversal_group=group, max_traversals=settings.get("maximum", 5))
                    if wire.get("source_port") == "output:done":
                        cfg.update(limit_fallback_for=group, limit_fallback_max=settings.get("maximum", 5))
            if wire["target"] == node_id:
                wire["target"] = target["id"]
                if marker == "reducer" and wire["kind"] == "route":
                    cfg.update(all_arrived=True, all_arrived_group=group)
        # Reconciliation reads the embedded recipe. Preserve the authored port
        # settings there as well as on the installed route records.
        for block in owned:
            structure = block.get("duty", {}).get("parameters", {}).get("family_structure")
            if not structure:
                continue
            local_ids = {e["id"]: e["key"] for e in block["elements"]}
            declarations = {row["key"]: row for row in structure.get("wires", [])}
            for wire in wires:
                row = declarations.get(local_ids.get(wire["id"]))
                if row:
                    for key in ("traversal_group", "max_traversals", "limit_fallback_for",
                                "limit_fallback_max", "all_arrived", "all_arrived_group"):
                        if key in wire.get("config", {}):
                            row.setdefault("config", {})[key] = wire["config"][key]
        return target["id"]

    with MemberStaging(actor) as members:
        stored, identity = graph_edits.commit_lineage_edit(
            lineage_id, actor, edit, reason="编辑流控节点", expected_revision=revision,
            members=members, full_view=False)
    return {"node_id":identity, "revision":stored["revision"]}
