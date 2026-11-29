"""Discovery and dispatch for declared tool capabilities."""
from __future__ import annotations

from .hatg import routing
from .hatg.contracts import InstructionCall, InstructionContext, InstructionError, invalid, normalize_error
from .hatg.kernel import new_instruction_id
from .resources import tool_store
from .tool_contracts import tool_declarations


def builtin_tool_definitions():
    """Resource registration fields derived from installed declarations, without running handlers."""
    from .execution.harness_isa_tool import ResidentIsaTool

    isa = ResidentIsaTool().tool("")
    descriptions = {"hatg_instruction": [isa.description]}
    for declaration in tool_declarations().values():
        module = declaration.tool
        if module == "hatg_instruction":
            raise ValueError("Reserved instruction tool")
        descriptions.setdefault(module, []).append(declaration.description)
    return {
        "builtin:" + module: {
            "name": module, "title": module, "description": "\n".join(description),
            "usage": ("按指令名称及参数调用 HATG。" if module == "hatg_instruction" else
                      f"按能力名和声明的参数调用 {module}。"),
            "mount": {"type": "builtin", "name": module},
        }
        for module, description in descriptions.items()
    }


def list_tools(caller):
    modules = {}
    for declaration in tool_declarations().values():
        modules.setdefault(declaration.tool, []).append(declaration.schema())
    tools = []
    for identity in tool_store.builtin_mount_identities():
        capabilities = modules.get(identity["module"])
        if capabilities:
            tools.append({"tool_key": identity["tool_key"], "resource_id": identity["resource_id"],
                          "name": identity["name"], "capabilities": capabilities})
    return {"tools": tools}


def execute(payload, context: InstructionContext):
    try:
        if not isinstance(payload, dict) or set(payload) - {
            "tool", "operation", "arguments", "idempotency_key", "expected_version"
        }:
            raise invalid("Invalid tool call fields")
        ref, operation = payload.get("tool"), payload.get("operation")
        if not isinstance(ref, str) or not ref or not isinstance(operation, str) or not operation:
            raise invalid("tool and operation must be nonempty strings")
        if not isinstance(payload.get("arguments"), dict):
            raise invalid("arguments must be an object")
        try:
            if ref.startswith("builtin:"):
                record = tool_store.get_tool_by_key(ref)
            elif ref.startswith("tool_"):
                record = tool_store.get_tool(ref)
            else:
                raise KeyError(ref)
        except KeyError:
            raise InstructionError("instruction.unknown", f"Unknown tool: {ref}") from None
        declaration = tool_declarations().get(operation)
        mount = record.get("mount") or {}
        if declaration is None or mount.get("type") != "builtin" or mount.get("name") != declaration.tool:
            raise InstructionError("instruction.unknown", f"Unknown operation {operation} for tool {ref}")
        call = InstructionCall.from_payload({key: value for key, value in payload.items()
                                             if key not in {"operation", "tool"}} | {"instruction": operation})
        receipt = routing.execute(call, context, scope="tool").to_payload()
    except Exception as exc:
        return {"call_id": new_instruction_id("entry"), "status": "failed", "replayed": False,
                "error": normalize_error(exc).to_dict()}
    field = "result" if receipt["status"] == "committed" else "error"
    return {"call_id": receipt["instruction_id"], "status": receipt["status"],
            "replayed": receipt["replayed"], field: receipt.get(field)}
