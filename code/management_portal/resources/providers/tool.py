"""Public Tool resources: provider contracts, content, mutations and index projection."""
from __future__ import annotations

import json

from .. import tool_store

from ..tool_contracts import REGISTER_CONTRACT, UPDATE_CONTRACT


def ensure_portal_tools():
    """Register installed code tools and return stable tool_key -> record.

    Keys follow application refs; mount names follow the actual model functions.
    Historical keys stay in the store and in this mapping after code removal.
    """
    from management_portal.application_tool_contracts import tool_declarations
    from management_portal.execution.harness_isa_tool import ResidentIsaTool

    def fields(name, description, schema, constraints=None):
        usage = f'调用 {name}，参数遵循以下 JSON Schema：\n' + json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
        if constraints:
            usage += '\n字段组合约束：' + json.dumps(constraints, ensure_ascii=False, separators=(',', ':'))
        return {'title': name, 'description': description, 'usage': usage,
                'mount': {'type': 'portal', 'name': name}}

    # Construct only the declaration; no invocation, caller lookup or network IO.
    isa = ResidentIsaTool().tool('')
    declarations = {'portal:hatg_instruction': fields(isa.name, isa.description, isa.input_schema)}
    for ref, declaration in tool_declarations().items():
        key = 'portal:' + ref.removeprefix('application:')
        if key in declarations:
            raise ValueError(f'Duplicate builtin Tool key: {key}')
        schema = declaration.schema()
        constraints = {key: schema[key] for key in ('one_of', 'any_of') if schema[key]}
        declarations[key] = fields(declaration.name, declaration.description, schema['input_schema'], constraints)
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
    resource_type = "tool"
    collection = tool_store.COLLECTION

    def validate(self, resource_id, raw):
        from management_common.resource_identity import get_resource_type_registry
        get_resource_type_registry().validate(resource_id, "tool")
        if raw.get("resource_id") != resource_id or raw.get("resource_type") != "tool":
            raise ValueError("Tool registry identity mismatch")
        # Historical Portal declarations remain readable even after an adapter disappears.
        return raw

    def project(self, item, *, adapter):
        from management_portal.resource_index_records import resource_record
        attributes = {"tool_key": item.get("tool_key", ""), "version": item["version"]}
        mount = item.get("mount") or {}
        if mount.get("type") in {"portal", "mcp"}:
            attributes["mount_type"] = mount["type"]
        return resource_record(resource_id=item["resource_id"], resource_type="tool", title=item["title"],
            summary=item["description"], adapter=adapter, modified_at=item["updated_at"],
            attributes=attributes,
            search_terms=[item["usage"]])
