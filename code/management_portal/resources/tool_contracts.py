"""Tool mutation contracts and complete-record validation."""
from management_portal.tool_mounts import validate_mount
from .errors import ResourceOperationError

_PROPERTIES = {
    "title": {"type": "string", "pattern": r"\S", "description": "工具名称。"},
    "description": {"type": "string", "maxLength": 16000, "description": "说明；与 usage 合计不超过 16000 字符。"},
    "usage": {"type": "string", "maxLength": 16000, "description": "使用方式；与 description 合计不超过 16000 字符。"},
    "mount": {"type": ["object", "null"], "description": "可选挂载；null 移除。由对应适配器校验。",
              "oneOf": [
                  {"type": "null"},
                  {"type": "object", "required": ["type", "name"], "additionalProperties": False,
                   "properties": {"type": {"const": "portal", "description": "Portal 函数挂载。"}, "name": {"type": "string", "description": "实际提供的 Portal 函数名。"}}},
                  {"type": "object", "required": ["type", "connection"], "additionalProperties": False,
                   "properties": {"type": {"const": "mcp", "description": "MCP 服务器挂载。"}, "connection": {"type": "object", "description": "MCP 连接文档；包含 transport 与 protocol_version。"}}},
              ]},
}
REGISTER_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "登记公共工具；说明与使用方式合计最多 16000 字符，挂载由适配器验证。",
    "required": ["title", "description", "usage"], "additionalProperties": False,
    "properties": _PROPERTIES,
}
UPDATE_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "局部更新公共工具；合并后验证字符预算，Portal 内置工具只读。",
    "minProperties": 1, "additionalProperties": False,
    "properties": {**_PROPERTIES, "expected_version": {"type": "string", "minLength": 1, "description": "读取时返回的版本；可选并发保护。"}},
}


def normalize_fields(fields):
    from .mutation_contracts import validate_mutation_payload
    validate_mutation_payload(REGISTER_CONTRACT, fields, resource_type="tool", operation="register")
    if len(fields["description"]) + len(fields["usage"]) > 16000:
        raise ResourceOperationError("invalid_argument", "description 与 usage 合计不能超过 16000 字符")
    result = {key: fields[key] for key in ("title", "description", "usage")}
    result["title"] = result["title"].strip()
    mount = validate_mount(fields.get("mount"))
    if mount is not None:
        result["mount"] = mount
    return result

