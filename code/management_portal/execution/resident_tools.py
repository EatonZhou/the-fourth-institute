"""Assemble builtin operations from local declarations and call them over signed RPC."""
from __future__ import annotations

import json
import secrets

from management_portal.hatg.catalog import instruction_catalog
from management_portal.tools.tool_names import builtin_function_name

from .harness.core import HarnessTool, current_tool_call_id, stable_json_result


def rpc(method, params, *, caller):
    from management_common.rpc_auth import request_auth
    from management_common.service.socket import connect_service
    from management_portal.hatg.socket_rpc import web_service_socket, _decode
    path = web_service_socket()
    request_id = secrets.token_hex(12)
    payload = {"id": request_id, "method": method, "params": params,
               "auth": request_auth(method, params, socket_path=path, actor=caller)}
    connection, _ = connect_service(path, timeout=2700)
    with connection:
        connection.sendall(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
        with connection.makefile("rb") as stream:
            return _decode("web", stream.readline(), request_id)["result"]


def materialize(record, capabilities, *, caller, execution_id):
    catalog = instruction_catalog(scope="tool")
    ref, module = record["resource_id"], record["mount"]["name"]
    from management_common.resource.lifecycle import LifecycleStore
    scope = LifecycleStore().for_actor(caller)
    attached, observations, dependencies = [], [], {}
    for operation in capabilities:
        item = catalog.get(operation)
        if item is None or item.surface != "tool" or item.tool != module:
            observations.append({"ref": ref, "operation": operation, "observation": "missing", "reason": "tool_missing"})
            continue
        declaration = item.schema()
        name = builtin_function_name(ref, record["name"], operation)
        dependencies[operation] = {**declaration, "owner": item.owner, "function_name": name}

        def handler(arguments, operation=operation):
            if not isinstance(arguments, dict) or set(arguments) - {"arguments", "idempotency_key", "expected_version"}:
                raise ValueError("Expected arguments and optional tool call controls")
            call = {**arguments, "tool": ref, "operation": operation}
            if not call.get("idempotency_key") and current_tool_call_id():
                call["idempotency_key"] = "tool:" + current_tool_call_id()
            return json.dumps(rpc("tools.execute", {"call": call, "execution_id": execution_id, "resource_lifecycle_id": scope}, caller=caller), ensure_ascii=False)

        schema = {"type": "object", "properties": {
            "arguments": declaration["input_schema"],
            "idempotency_key": {"type": "string", "maxLength": 240},
            "expected_version": {"type": ["integer", "string", "object"]}},
            "required": ["arguments"], "additionalProperties": False}
        attached.append(HarnessTool(name=name,
            description=item.description, input_schema=schema, handler=handler, capability_ref=ref,
            local_name=operation, read_only=not item.mutates, stable_result=stable_json_result("call_id", "replayed")))
    return attached, observations, {ref: dependencies}
