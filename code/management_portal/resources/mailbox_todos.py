"""User-owned Todo resources; the existing table is the sole storage owner."""
from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
import hashlib
import json
import re
import uuid
from datetime import date as Date, datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo
from management_common.clock import utc_now_iso_auto as _now
from management_common.domain_database import DomainDatabase
from management_common.database.time import iso_time
from management_common.principal.principal_core import actor_principal, validate_user_id
from management_portal.resources.errors import ResourceVersionConflict

RESOURCE_TYPE = "mailbox_todo"
ID_PATTERN = re.compile(r"mailbox_todo_[0-9a-f]{12}\Z")
TODO_COLUMNS = ("todo_id,user_id,text,date,completed,position,created_by,created_at,"
                "updated_at,indent,version,creation_fingerprint")
DDL = """
CREATE TABLE IF NOT EXISTS mailbox_todos (
 todo_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
 text TEXT NOT NULL CONSTRAINT mailbox_todos_nonempty CHECK (char_length(text) > 0),
 date TEXT NOT NULL, completed BOOLEAN NOT NULL DEFAULT FALSE, position BIGINT NOT NULL,
 created_by TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
 indent INTEGER NOT NULL DEFAULT 0 CHECK (indent BETWEEN 0 AND 4),
 version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0), creation_fingerprint TEXT
);
-- Earlier installations enforced a maximum of 100 characters. Every
-- existing row already satisfies the weaker non-empty invariant.
DO $todos$
BEGIN
 IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='mailbox_todos'::regclass
            AND conname='mailbox_todos_text_check') THEN
  ALTER TABLE mailbox_todos DROP CONSTRAINT mailbox_todos_text_check,
    ADD CONSTRAINT mailbox_todos_nonempty CHECK (char_length(text) > 0) NOT VALID;
 END IF;
END $todos$;
CREATE INDEX IF NOT EXISTS mailbox_todos_user_order ON mailbox_todos(user_id,date DESC,completed,position,todo_id);
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase("portal_ui", "mailbox_todos", DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def _notify_reader_after_commit(user_id):
    from management_portal.notifications import publish_projection_change

    database().database.after_commit(
        lambda: publish_projection_change("user_todos", "current", actor=user_id, fields=["items"])
    )


def _identity(value):
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise KeyError(value)
    return value


def _require_active_user(user_id):
    from management_portal.permission_system.access.portal_access_control import get_portal_access_store
    access = get_portal_access_store()
    user = access.user(user_id)
    if not user.get("configured") and access.active_session_version(user_id) is None:
        raise KeyError(user_id)
    if user.get("status") == "disabled":
        raise ValueError("待办接收用户已停用")


def authorize(caller, user_id, *, operation="read", resource_id=None):
    """Delegate to the existing scoped PAR instruction, including explicit denies."""
    from management_portal import permission_system
    user_id = validate_user_id(user_id)
    actor = actor_principal(caller)
    if actor.kind == "user" and actor.id != user_id:
        raise PermissionError("用户只能查看和操作自己的待办")
    if operation == "create":
        name, args = "RegisterResource", {"resource_type": "mailbox_todo", "fields": {"user_id": user_id}}
    elif not resource_id:
        name, args = "SearchResources", {"resource_type": "mailbox_todo", "user_id": user_id}
    elif operation == "read":
        name, args = "ReadResource", {"address": resource_id}
    elif operation == "delete":
        name, args = "UnregisterResource", {"resource_id": resource_id}
    else:
        name = "UpdateResource"
        args = {"resource_id": resource_id, "changes": {"order": {}} if operation == "order" else {}}
    if not permission_system.allows(caller, name, args):
        raise PermissionError("PAR 拒绝待办操作")
    return user_id


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("待办不能为空")
    return value.strip()


def _date(value):
    if value is None:
        return datetime.now(ZoneInfo("Asia/Hong_Kong")).date().isoformat()
    if isinstance(value, str):
        try:
            if Date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise ValueError("待办日期须为 YYYY-MM-DD")


def _body(row):
    return {"resource_id": row["todo_id"], **{key: row[key] for key in (
        "user_id", "text", "date", "completed", "indent", "position", "created_by", "version")},
        "created_at": iso_time(row["created_at"]), "updated_at": iso_time(row["updated_at"])}


def _row(connection, resource_id):
    row = connection.execute(f"SELECT {TODO_COLUMNS} FROM mailbox_todos WHERE todo_id=%s", (_identity(resource_id),)).fetchone()
    if row is None:
        raise KeyError(resource_id)
    return row


def _authorized(connection, resource_id, caller, operation):
    row = _row(connection, resource_id)
    try:
        authorize(caller, row["user_id"], operation=operation, resource_id=resource_id)
    except PermissionError:
        if actor_principal(caller).kind == "user":
            raise KeyError(resource_id) from None
        raise
    return row


def lookup_resource(resource_id):
    """Internal permission/index fact lookup; not a public read entry."""
    with database().read() as connection:
        return _body(_row(connection, resource_id))


def projection_revision():
    """Every edit and displacement increments version. Creation distinguishes reused IDs."""
    with database().read() as connection:
        return connection.execute(
            """SELECT md5(coalesce(string_agg(
                jsonb_build_array(todo_id, user_id, version, extract(epoch FROM created_at),
                                  creation_fingerprint)::text, ',' ORDER BY todo_id), ''))
                FROM mailbox_todos"""
        ).fetchone()[0]


def all_items():
    """Internal projection snapshot; consumers must apply caller authorization."""
    with database().read() as connection:
        return [_body(row) for row in connection.execute(f"SELECT {TODO_COLUMNS} FROM mailbox_todos ORDER BY user_id,date DESC,position,todo_id")]


def _items_by_owner(connection, owners):
    """Fetch only a selected page or authorized batch. Never follow a changed owner."""
    if not owners:
        return {}
    rows = connection.execute(
        f"SELECT {TODO_COLUMNS} FROM mailbox_todos WHERE todo_id = ANY(%s)",
        (list(owners),),
    )
    return {row["todo_id"]: _body(row) for row in rows if owners[row["todo_id"]] == row["user_id"]}


def reference_items(caller, owners, readable):
    """Apply domain privacy once per distinct User within this reference operation."""
    access = {}
    selected = {}
    denied = set()
    for identifier, user_id in owners.items():
        if user_id not in access:
            try:
                authorize(caller, user_id)
            except PermissionError:
                access[user_id] = False
            else:
                access[user_id] = True
        if not access[user_id]:
            # Match _authorized: hide another User's identities from a User.
            if actor_principal(caller).kind != "user":
                denied.add(identifier)
        elif identifier in readable:
            selected[identifier] = user_id
        else:
            denied.add(identifier)
    with database().read() as connection:
        return _items_by_owner(connection, selected), denied


def get(caller, resource_id):
    with database().read() as connection:
        return _body(_authorized(connection, resource_id, caller, "read"))


def resource_record(item):
    return {"resource_id": item["resource_id"], "resource_type": RESOURCE_TYPE,
            "title": item["text"], "version": item["version"], "user_id": item["user_id"],
            "project_ids": [], "attributes": dict(item)}


def create(caller, text, *, user_id, date=None, resource_id=None):
    from management_portal import permission_system
    recipient = authorize(caller, user_id, operation="create")
    _require_active_user(recipient)
    text = _text(text)
    # Retrying an unspecified date after midnight still identifies the same request.
    fingerprint = hashlib.sha256(json.dumps([caller, recipient, text, date], ensure_ascii=False).encode()).hexdigest()
    day, now = _date(date), _now()
    identifier = _identity(resource_id) if resource_id is not None else "mailbox_todo_" + uuid.uuid4().hex[:12]
    with database().transaction(recipient) as connection:
        authorize(caller, recipient, operation="create")
        _require_active_user(recipient)
        existing = connection.execute(f"SELECT {TODO_COLUMNS} FROM mailbox_todos WHERE todo_id=%s", (identifier,)).fetchone()
        from .registration import complete_reserved
        complete_reserved(identifier, connection)
        if existing is not None:
            if existing["creation_fingerprint"] != fingerprint:
                raise ValueError("Todo creation identity was reused for another request")
            # A delivery retry only proves knowledge of the original payload.
            # An edited row is a fresh read, including the owner's private edits.
            if existing["version"] != 1:
                authorize(caller, existing["user_id"])
                if not all(permission_system.allows(caller, name, {"address": identifier})
                           for name in ("ResolveResource", "ReadResource")):
                    raise PermissionError("Todo read denied")
            return _body(existing)
        position = connection.execute("SELECT COALESCE(MAX(position),0)+1 FROM mailbox_todos WHERE user_id=%s", (recipient,)).fetchone()[0]
        connection.execute("""INSERT INTO mailbox_todos
            (todo_id,user_id,text,date,position,created_by,created_at,updated_at,creation_fingerprint)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""", (identifier,recipient,text,day,position,caller,now,now,fingerprint))
        item = _body(_row(connection, identifier))
        permission_system.sync_resource(resource_record(item), resource_type=RESOURCE_TYPE, connection=connection)
        _notify_reader_after_commit(recipient)
        return item


def update(caller, resource_id, changes, *, expected_version):
    if type(expected_version) is not int or expected_version < 1:
        raise ValueError("expected_version 必须为读取时返回的正整数版本")
    if not isinstance(changes, dict) or not changes or set(changes) - {"text", "date", "completed", "indent", "order"}:
        raise ValueError("只支持 text、date、completed、indent 或独立的 order")
    values = dict(changes)
    if "order" in values:
        if set(values) != {"order"}:
            raise ValueError("order 不得与普通字段混用")
        order = values["order"]
        if not isinstance(order, dict) or len(order) != 1 or not set(order) <= {"direction", "before_id", "after_id"}:
            raise ValueError("order 须且只能指定 direction、before_id、after_id 中一个")
        if "direction" in order and order["direction"] not in {"up", "down"}:
            raise ValueError("direction 须为 up 或 down")
        if "direction" not in order:
            _identity(next(iter(order.values())))
    else:
        if "text" in values:
            values["text"] = _text(values["text"])
        if "date" in values:
            if values["date"] is None:
                raise ValueError("date 不可为空")
            values["date"] = _date(values["date"])
        if "completed" in values and type(values["completed"]) is not bool:
            raise ValueError("completed 须为布尔值")
        if "indent" in values and (type(values["indent"]) is not int or not 0 <= values["indent"] <= 4):
            raise ValueError("indent 须为 0–4 的整数")
    operation = "order" if "order" in values else "update"
    with database().read() as connection:
        user_id = _authorized(connection, resource_id, caller, operation)["user_id"]
    with database().transaction(user_id) as connection:
        row = _authorized(connection, resource_id, caller, operation)
        if row["version"] != expected_version:
            raise ResourceVersionConflict(expected_version=expected_version, current_version=row["version"])
        if operation == "order":
            if _reorder(connection, row, values["order"], caller):
                _notify_reader_after_commit(user_id)
        elif any(row[key] != value for key, value in values.items()):
            item = {**dict(row), **values}
            if not row["completed"] and not item["completed"] and item["text"] != row["text"]:
                item["date"] = values.get("date") or _date(None)
                first_position = connection.execute(
                    """SELECT COALESCE(MIN(position) - 1, 0) FROM mailbox_todos
                       WHERE user_id=%s AND date=%s AND todo_id<>%s""",
                    (user_id, item["date"], resource_id),
                ).fetchone()[0]
                # Keep the current position if the item is already first on that day.
                item["position"] = (min(row["position"], first_position)
                                    if item["date"] == row["date"] else first_position)
            connection.execute(
                """UPDATE mailbox_todos SET text=%s,date=%s,completed=%s,indent=%s,position=%s,
                   updated_at=%s,version=version+1 WHERE todo_id=%s""",
                (item["text"], item["date"], item["completed"], item["indent"], item["position"], _now(), resource_id),
            )
            _notify_reader_after_commit(user_id)
        return _body(_row(connection, resource_id))


def _reorder(connection, row, order, caller):
    identifier, user_id = row["todo_id"], row["user_id"]
    anchor_id = order.get("before_id", order.get("after_id"))
    if anchor_id == identifier:
        raise ValueError("不能以待办自身作为移动目标")
    anchor = _authorized(connection, anchor_id, caller, "order") if anchor_id is not None else row
    if anchor["user_id"] != user_id:
        raise KeyError(anchor_id)
    day = anchor["date"]
    rows = connection.execute(
        "SELECT todo_id,position FROM mailbox_todos WHERE user_id=%s AND date=%s ORDER BY position,todo_id",
        (user_id, day),
    ).fetchall()
    ids = [item["todo_id"] for item in rows]
    previous_order = {value: position for position, value in enumerate(ids)}
    previous_rows = {item["todo_id"]: item for item in rows}
    if anchor_id is not None:
        ids = [value for value in ids if value != identifier]
        ids.insert(ids.index(anchor_id) + ("after_id" in order), identifier)
    else:
        current = ids.index(identifier)
        target = current + (-1 if order["direction"] == "up" else 1)
        if not 0 <= target < len(ids):
            return False
        ids[current], ids[target] = ids[target], ids[current]
    moved = [(value, position) for position, value in enumerate(ids)
             if previous_order.get(value) != position or previous_rows[value]["position"] != position]
    if not moved:
        return False
    connection.execute(
        """UPDATE mailbox_todos AS t
              SET position=m.position, date=%s, updated_at=%s, version=t.version+1
             FROM unnest(%s::text[], %s::bigint[]) AS m(todo_id, position)
            WHERE t.user_id=%s AND t.todo_id=m.todo_id""",
        (day, _now(), [key for key, _ in moved], [pos for _, pos in moved], user_id),
    )
    return True


def delete(caller, resource_id):
    from management_portal import permission_system
    with database().read() as connection:
        user_id = _authorized(connection, resource_id, caller, "delete")["user_id"]
    with database().transaction(user_id) as connection:
        item = _body(_authorized(connection, resource_id, caller, "delete"))
        connection.execute("DELETE FROM mailbox_todos WHERE todo_id=%s", (resource_id,))
        permission_system.unregister_resources([resource_id], connection=connection)
        from .directory.registrations import record_removal
        record_removal(connection,"mailbox_todo",resource_id,actor=caller,title=item.get("title",""),owner_id=user_id)
        _notify_reader_after_commit(user_id)
        return item


def search_resources(caller, *, user_id, q="", limit=50, cursor=None, readable_ids=None):
    user_id = authorize(caller, user_id)
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError("limit 必须为 1–5000")
    if not isinstance(q, str):
        raise ValueError("q 必须为字符串")
    if cursor is None or cursor == "":
        offset = 0
    elif isinstance(cursor, str) and cursor.isascii() and cursor.isdigit():
        offset = int(cursor)
    else:
        raise ValueError("无效的 Todo 分页 cursor")
    db = database()
    # Keep counts, ordering and page bodies on the same snapshot. Inside a
    # writer, retain read-your-writes by using a single statement instead.
    in_transaction = db.database._current_connection() is not None
    columns = TODO_COLUMNS if in_transaction else ("todo_id,completed,text" if q else "todo_id,completed")
    needle = q.casefold()
    with (db.read() if in_transaction else db.database.readonly_snapshot()) as connection:
        authorize(caller, user_id)
        rows = connection.execute(
            f"SELECT {columns} FROM mailbox_todos WHERE user_id=%s ORDER BY date DESC,position,todo_id",
            (user_id,),
        )
        selected = [row for row in rows if not needle or needle in row["text"].casefold() or q == row["todo_id"]]
        if readable_ids is not None:
            permitted = readable_ids([row["todo_id"] for row in selected])
            selected = [row for row in selected if row["todo_id"] in permitted]
        end = offset + limit
        page = selected[offset:end]
        if in_transaction:
            items = [_body(row) for row in page]
        else:
            owners = {row["todo_id"]: user_id for row in page}
            bodies = _items_by_owner(connection, owners)
            items = [bodies[identifier] for identifier in owners]
    return {"items": [resource_record(item) for item in items], "total": len(selected),
            "pending_count": sum(not row["completed"] for row in selected),
            "next_cursor": str(end) if end < len(selected) else None}
