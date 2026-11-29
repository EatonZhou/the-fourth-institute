"""Tool mutation contracts and complete-record validation."""
from management_portal.tool_mounts import validate_mount, valid_tool_name
from .errors import ResourceOperationError

_PROPERTIES = {
    "name": {"type": "string", "pattern": "^(?!.*__)[A-Za-z0-9_]{1,20}$", "description": "部署内唯一的工具名。带挂载时必填，系统名和内置模块名保留。"},
    "title": {"type": "string", "pattern": r"\S", "description": "工具名称。"},
    "description": {"type": "string", "description": "说明。"},
    "usage": {"type": "string", "description": "使用方式。"},
    "mount": {"type": ["object", "null"], "description": "可选挂载；null 移除。由对应适配器校验。",
              "oneOf": [
                  {"type": "null"},
                  {"type": "object", "required": ["type", "name"], "additionalProperties": False,
                   "properties": {"type": {"const": "builtin", "description": "Portal 函数挂载。"}, "name": {"type": "string", "description": "内置模块名。"}}},
                  {"type": "object", "required": ["type", "connection"], "additionalProperties": False,
                   "properties": {"type": {"const": "mcp", "description": "MCP 服务器挂载。"}, "connection": {"type": "object", "description": "MCP 连接文档；包含 transport 与 protocol_version。"}}},
              ]},
}
REGISTER_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "登记公共工具；挂载由适配器验证。",
    "required": ["title", "description", "usage"], "additionalProperties": False,
    "allOf": [{"if": {"required": ["mount"], "properties": {"mount": {"type": "object"}}},
               "then": {"required": ["name"]}}],
    "properties": _PROPERTIES,
}
UPDATE_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "局部更新公共工具；Portal 内置工具只读。",
    "minProperties": 1, "additionalProperties": False,
    "properties": {**_PROPERTIES, "expected_version": {"type": "string", "minLength": 1, "description": "读取时返回的版本；可选并发保护。"}},
}


def normalize_fields(fields, *, builtin=False):
    from .mutation_contracts import validate_mutation_payload
    validate_mutation_payload(REGISTER_CONTRACT, fields, resource_type="tool", operation="register")
    result = {key: fields[key] for key in ("title", "description", "usage")}
    result["title"] = result["title"].strip()
    mount = validate_mount(fields.get("mount"))
    if mount is not None or "name" in fields:
        name = fields.get("name")
        if not (builtin and mount and mount["type"] == "builtin" and name == mount["name"]) and not valid_tool_name(name):
            raise ResourceOperationError("invalid_argument", "工具名无效或已保留")
        result["name"] = name
    if mount is not None:
        result["mount"] = mount
    return result

