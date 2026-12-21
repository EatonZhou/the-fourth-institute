"""Generic resource adapters for the single Mailbox Todo domain owner."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
from management_portal.resources import mailbox_todos as owner


_TEXT = {"type": "string", "pattern": r"^\s*\S[\s\S]*$", "description": "待办正文；去首尾空白后不能为空。"}
_DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$", "description": "YYYY-MM-DD 日期；真实日历日期由领域检查。"}
_ANCHOR = {"type": "string", "pattern": r"^mailbox_todo_[0-9a-f]{12}$", "description": "同用户的锚点待办 ID；跨日期移动会使用锚点日期，权限和位置在锁内检查。"}
REGISTER_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "创建用户私有待办；领域核对真实 caller 的用户管理权限。",
    "required": ["user_id", "text"], "additionalProperties": False,
    "properties": {
        "user_id": {"type": "string", "pattern": r"\S", "description": "已配置且活跃的目标用户 ID。"},
        "text": _TEXT,
        "date": {**_DATE, "type": ["string", "null"], "description": "YYYY-MM-DD；省略或 null 使用站点当天日期。"},
    },
}
UPDATE_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "更新私有待办；order 独立于内容修改，原子校验原行和锚点。",
    "required": ["expected_version"], "minProperties": 2, "additionalProperties": False,
    "properties": {
        "expected_version": {"type": "integer", "minimum": 1, "description": "严格整数版本，来自当前待办；可由信封提供。"},
        "text": _TEXT, "date": _DATE,
        "completed": {"type": "boolean", "description": "是否完成。"},
        "indent": {"type": "integer", "minimum": 0, "maximum": 4, "description": "缩进级别 0–4。"},
        "order": {"type": "object", "minProperties": 1, "maxProperties": 1, "additionalProperties": False,
                  "description": "仅选 direction、before_id、after_id 之一。",
                  "properties": {"direction": {"type": "string", "enum": ["up", "down"], "description": "向上或向下移动。"},
                                 "before_id": _ANCHOR, "after_id": _ANCHOR}},
    },
    "allOf": [{"if": {"required": ["order"]}, "then": {"maxProperties": 2}}],
}


def query_resources(*, actor, user_id, q, limit, offset, readable_ids):
    """Scoped discovery: owner authorizes before filtering, counting and paging."""
    result = owner.search_resources(actor, user_id=user_id, q=q, limit=limit,
                                    cursor=str(offset), readable_ids=readable_ids)
    return {"resources": result["items"], "total": result["total"],
            "pending_count": result["pending_count"], "next_cursor": result["next_cursor"]}


_reference_roots = ContextVar("todo_reference_roots", default=None)


@contextmanager
def reference_roots(service, ids, actor):
    """Share owner reads only while resolving this actor's bare Todo references."""
    service.resource_types.require(owner.RESOURCE_TYPE)
    owners = permission_users(ids)
    readable = {rid for rid in owners if service._access.can_read({"resource_id": rid}, actor=actor)}
    items, denied = owner.reference_items(actor, owners, readable)
    token = _reference_roots.set((service, actor, ids, items, denied))
    try:
        yield
    finally:
        _reference_roots.reset(token)
        ids.clear()
        items.clear()
        denied.clear()


def install_resolver(service):
    def resolve(address, *, actor="", **_context):
        batch = _reference_roots.get()
        if batch and batch[0] is service and batch[1] == actor and address in batch[2]:
            if address in batch[4]:
                raise PermissionError("Todo access denied")
            item = batch[3][address]
        else:
            item = owner.get(actor, address)
        return {"address": address, "root_id": address, "resource_type": "mailbox_todo",
                "target_kind": "mailbox_todo", "record": owner.resource_record(item),
                "detail": item, "content_kind": "json", "exists": True}

    def read(resolved, *, actor="", max_bytes=4 * 1024 * 1024, **_context):
        # ResourceService pins this resolver and authorizes the current row
        # before this call. Serialize exactly the version that it checked.
        # Recheck the domain role at delivery even for an already supplied row.
        owner.authorize(actor, resolved["detail"]["user_id"])
        data = json.dumps(resolved["detail"], ensure_ascii=False).encode()
        if len(data) > max_bytes:
            raise ValueError("Todo content exceeds byte limit")
        return data, "application/json", resolved

    service.register_resolver("mailbox_todo", resolve, read_content=read, query=query_resources,
                              reference_roots=reference_roots)


def install_mutation_provider(service):
    def register(payload, *, actor="", resource_id="", **_context):
        if not isinstance(payload, dict) or not {"text", "user_id"} <= set(payload) or set(payload) - {"text", "user_id", "date"}:
            raise ValueError("Todo 注册字段为必填 user_id、text 及可选 date")
        return owner.resource_record(owner.create(actor, payload["text"], user_id=payload["user_id"],
                                                 date=payload.get("date"), resource_id=resource_id))

    def update(resource_id, payload, *, actor="", **_context):
        changes = dict(payload)
        version = changes.pop("expected_version", None)
        return owner.resource_record(owner.update(actor, resource_id, changes, expected_version=version))

    def unregister(resource_id, *, actor="", **_context):
        return owner.resource_record(owner.delete(actor, resource_id))

    service.register_mutation_provider("mailbox_todo", register=register, update=update,
                                      register_contract=REGISTER_CONTRACT, update_contract=UPDATE_CONTRACT,
                                      unregister=unregister, service_managed_registration=True)


def permission_users(resource_ids):
    """Owner-only permission projection: IDs and User scope, never Todo content."""
    identifiers = list(dict.fromkeys(resource_ids))
    if not identifiers:
        return {}
    if any(not isinstance(value, str) or not owner.ID_PATTERN.fullmatch(value) for value in identifiers):
        raise ValueError("Invalid Todo resource identity")
    with owner.database().database.read() as connection:
        if connection.execute("SELECT to_regclass('mailbox_todos')").fetchone()[0] is None:
            return {}
        rows = connection.execute(
            "SELECT todo_id,user_id FROM mailbox_todos WHERE todo_id = ANY(%s)",
            (identifiers,),
        ).fetchall()
    return {row["todo_id"]: row["user_id"] for row in rows}


def creation_user(caller, fields):
    """Supply facts to PAR without recursively asking it for authorization."""
    recipient = owner.validate_user_id(fields.get("user_id"))
    owner._require_active_user(recipient)
    return recipient
