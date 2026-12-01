"""Public Tool resources: provider contracts, content, mutations and index projection."""
from __future__ import annotations

import json

from .. import tool_store

from ..tool_contracts import REGISTER_CONTRACT, UPDATE_CONTRACT


def module_definitions():
    from management_portal.resources.tool_gateway import builtin_tool_definitions
    from management_portal.tools.tool_contracts import tool_declarations

    fields = builtin_tool_definitions()
    operations = {key: [] for key in fields}
    operations["builtin:hatg_instruction"] = ["hatg_instruction"]
    for declaration in tool_declarations().values():
        operations["builtin:" + declaration.tool].append(declaration.name)
    return {key: dict(record, capabilities=sorted(operations[key])) for key, record in fields.items()}


def install_portal_tools(declarations):
    """Explicit owner installation of declarations supplied by the publisher/installer."""
    tool_store.install_tool_storage()
    return tool_store.ensure_builtin_tools(declarations)


def install_resolver(service):
    def resolve(address, **_context):
        if "/" in address:
            raise KeyError(address)
        record = tool_store.get_tool(address)
        return {"address": address, "root_id": address, "resource_type": "tool", "target_kind": "tool",
                "record": record, "detail": record, "exists": True, "content_kind": "json",
                "filename": address + ".json"}

    def read(resolved, **_context):
        current = resolve(resolved["address"])
        return json.dumps(current["detail"], ensure_ascii=False).encode(), "application/json", current

    service.register_resolver("tool", resolve, read_content=read)


def install_mutation_provider(service):
    service.register_mutation_provider("tool", register_contract=REGISTER_CONTRACT, update_contract=UPDATE_CONTRACT,
        service_managed_registration=True,
        register=lambda payload, *, resource_id, actor="", **_: tool_store.register_tool(payload, resource_id=resource_id, actor=actor),
        update=lambda resource_id, payload, *, actor="": tool_store.update_tool(resource_id, payload, actor=actor),
        unregister=lambda resource_id, *, actor="": tool_store.unregister_tool(resource_id, actor=actor))


class ToolRegistryProjection:
    projection_version = "1"
    resource_type = "tool"
    collection = tool_store.COLLECTION

    def documents(self):
        return tool_store.get_tool_store().documents(tool_store.COLLECTION)

    def get(self, resource_id):
        return tool_store.get_tool_store().get(tool_store.COLLECTION, resource_id)

    def validate(self, resource_id, raw):
        from management_common.resource.identity import get_resource_type_registry
        get_resource_type_registry().validate(resource_id, "tool")
        if raw.get("resource_id") != resource_id or raw.get("resource_type") != "tool":
            raise ValueError("Tool registry identity mismatch")
        # Historical Portal declarations remain readable even after an adapter disappears.
        return raw

    def project(self, item, *, adapter):
        from management_portal.resources.resource_index_records import resource_record
        attributes = {"tool_key": item.get("tool_key", ""), "version": item["version"]}
        if item.get("name"):
            attributes["name"] = item["name"]
        if "capabilities" in item:
            attributes["capabilities"] = item["capabilities"]
        mount = item.get("mount") or {}
        if mount.get("type") in {"builtin", "mcp"}:
            attributes["mount_type"] = mount["type"]
        return resource_record(resource_id=item["resource_id"], resource_type="tool", title=item["title"],
            summary=item["description"][:500], adapter=adapter, modified_at=item["updated_at"],
            attributes=attributes,
            search_terms=[item["description"]])
