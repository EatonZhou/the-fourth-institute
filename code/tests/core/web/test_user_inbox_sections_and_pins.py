"""User Mailbox authority: sections, durable pins, scoped clearing and streaming.

:module: workbench.chat
:importance: P2
:design: decision_15f7df737ed5
"""

from tests.support.isa_test_support import installed_instruction_store
from types import SimpleNamespace

import pytest

from management_portal.web.views import agent_conversation_index_backend as index
from management_portal.society_service.conversation import read_state as read_state
from management_portal.web.views import mailbox_sources
from management_portal.web import web_isa
from management_portal.hatg.contracts import InstructionError
from tests.support.permission_test_support import permissions  # noqa: F401


def item(key, kind="resident", at="2026-10-13T00:00:00Z"):
    return {"key": key, "kind": kind, "updated_at": at}


def test_summary_reads_feature_prefixes_once_for_the_whole_mailbox(monkeypatch):
    from unittest.mock import Mock
    prefixes = Mock(return_value=("room:",))
    monkeypatch.setattr(mailbox_sources, "conversation_prefixes", prefixes)
    summary = index.summarize_entries([
        {**item("resident:one"), "unread": True, "attention_unread": False},
        {**item("room:two", "feature"), "attention_unread": True},
        {**item("post:three", "feature"), "unread": True},
    ])
    assert summary == {"unread_count": 2, "sections": {
        "conversation": {"count": 2, "unread_count": 1},
        "notification": {"count": 1, "unread_count": 1},
    }}
    prefixes.assert_called_once_with()


def unread_flags(actor):
    return {key: row["unread"] for key, row in read_state.load(actor)["rows"].items()}


def invocation(**arguments):
    return SimpleNamespace(caller="CASE-A", argument=arguments.get)


@pytest.fixture
def todo_users(monkeypatch):
    from management_portal.permission_system.access import portal_access_control
    active = {"CASE-A", "CASE-B", "sample_admin"}
    monkeypatch.setattr(portal_access_control, "get_portal_access_store", lambda: SimpleNamespace(
        user=lambda name: {"configured": name in active, "status": "active"}))
    monkeypatch.setattr(portal_access_control.PortalCredentialStore, "load", lambda self: {})


def owner_items(actor):
    from management_portal.resources import mailbox_todos
    return [entry["attributes"] for entry in mailbox_todos.search_resources(actor, user_id=actor)["items"]]


def test_personal_todos_validate_text_and_date_and_stay_private(todo_users):
    """个人待办校验文本日期且仅允许所属用户操作。"""
    from management_portal.resources import mailbox_todos as todos

    user = "CASE-A"
    created = todos.create(user, "😀" * 100, user_id=user, date="2026-10-13")
    identifier = created["resource_id"]
    assert todos.search_resources(user, user_id=user)["pending_count"] == 1
    assert owner_items("sample_admin") == []
    for text in ("", "  ", "中" * 101, "😀" * 101):
        with pytest.raises(ValueError, match="1–100"):
            todos.create(user, text, user_id=user)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        todos.create(user, "无效日期", user_id=user, date="2026-02-30")
    for operation in (lambda: todos.update("sample_admin", identifier, {"text": "改写"}, expected_version=1),
                      lambda: todos.delete("sample_admin", identifier),
                      lambda: todos.update("sample_admin", identifier, {"order": {"direction": "up"}}, expected_version=1)):
        with pytest.raises(KeyError) as missing:
            operation()
        assert missing.value.args == (identifier,)
    todos.update(user, identifier, {"text": "更新过的待办", "date": "2026-10-12", "completed": True}, expected_version=1)
    assert todos.search_resources(user, user_id=user)["pending_count"] == 0
    saved, = owner_items(user)
    assert (saved["text"], saved["date"], saved["completed"]) == ("更新过的待办", "2026-10-12", True)
    with pytest.raises(ValueError, match="只支持"):
        todos.update(user, identifier, {"created_by": "sample_admin"}, expected_version=saved["version"])
    todos.delete(user, identifier)
    assert owner_items(user) == []


def test_personal_todos_preserve_concurrent_additions_and_manual_order(todo_users):
    """个人待办并发新增不丢失且保留手工排序。"""
    from concurrent.futures import ThreadPoolExecutor
    from management_portal.resources import mailbox_todos as todos

    user = "CASE-A"
    with ThreadPoolExecutor(max_workers=4) as pool:
        created = list(pool.map(lambda n: todos.create(user, f"待办 {n}", user_id=user, date="2026-10-13"), range(8)))
    items = owner_items(user)
    assert {row["resource_id"] for row in created} == {row["resource_id"] for row in items}
    assert len(items) == len({item["position"] for item in items}) == 8
    second = items[1]
    identifier = second["resource_id"]
    moved = todos.update(user, identifier, {"order": {"direction": "up"}}, expected_version=second["version"])
    assert owner_items(user)[0]["resource_id"] == identifier
    completed = todos.update(user, identifier, {"completed": True}, expected_version=moved["version"])
    assert owner_items(user)[0]["resource_id"] == identifier
    assert todos.update(user, identifier, {"order": {"direction": "up"}}, expected_version=completed["version"]) == completed
    assert owner_items(user)[0]["completed"]
    todos.create(user, "更早的日期", user_id=user, date="2026-10-12")
    todos.create(user, "未来日期", user_id=user, date="2026-10-14")
    ordered = owner_items(user)
    assert ordered[0]["date"] == "2026-10-14" and ordered[-1]["date"] == "2026-10-12"


def test_personal_todos_drag_placement_and_indent_are_atomic_and_user_scoped(todo_users):
    """个人待办拖放与缩进原子更新并按用户隔离。"""
    from management_portal.resources import mailbox_todos as todos

    user = "CASE-A"
    a, b, c = [todos.create(user, text, user_id=user, date="2026-10-13") for text in ("父项", "子项", "另一项")]
    yesterday = todos.create(user, "昨天", user_id=user, date="2026-10-12")
    foreign = todos.create("sample_admin", "私有目标", user_id="sample_admin")
    assert a["indent"] == 0
    def change(record, changes):
        identifier = record["resource_id"]
        return todos.update(user, identifier, changes, expected_version=todos.get(user, identifier)["version"])
    change(b, {"indent": 2, "completed": True})
    change(c, {"order": {"before_id": a["resource_id"]}})
    assert [item["text"] for item in owner_items(user)] == ["另一项", "父项", "子项", "昨天"]
    moved = change(b, {"order": {"after_id": yesterday["resource_id"]}})
    assert (moved["date"], moved["indent"], moved["completed"]) == ("2026-10-12", 2, True)
    assert [item["text"] for item in owner_items(user)][-2:] == ["昨天", "子项"]
    for indent in (-1, 5, True, "1"):
        with pytest.raises(ValueError, match="indent"):
            change(b, {"indent": indent})
    before = owner_items(user)
    for placement, error in (({}, ValueError), ({"before_id": a["resource_id"], "direction": "up"}, ValueError),
                             ({"before_id": c["resource_id"]}, ValueError), ({"before_id": "mailbox_todo_000000000000"}, KeyError),
                             ({"after_id": foreign["resource_id"]}, KeyError)):
        with pytest.raises(error):
            change(c, {"order": placement})
    assert owner_items(user) == before


@pytest.fixture
def todo_isa(todo_users, monkeypatch):
    from management_common.portal.database import portal_database
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.kernel import InstructionKernel
    from management_portal.resources import isa
    from management_portal.resources.runtime import create_local_resource_service
    service = create_local_resource_service()
    monkeypatch.setattr(isa, "_service", lambda: service)
    kernel = InstructionKernel(isa.binding(), store=installed_instruction_store(portal_database(schema="todo_isa_test")))
    def execute(caller, name, arguments, **envelope):
        call = InstructionCall.from_payload({"instruction": name, "arguments": arguments, **envelope})
        return kernel.execute(call, InstructionContext(caller=caller, entry="web"))
    return execute


def test_resident_can_add_user_todo_via_isa_with_idempotency(todo_isa, permissions):
    """Resident 通过通用资源登记幂等地为有效用户添加待办。"""
    from management_portal.resources import mailbox_todos as todos

    resident = "resident_111111111111"
    from tests.support.permission_test_support import Fact
    permissions.users("CASE-A", "sample_admin", category="intern")
    permissions.place(Fact("resident", resident))
    def create(fields, **options):
        return todo_isa(resident, "RegisterResource", {"resource_type": "mailbox_todo", "fields": fields}, **options)
    fields = {"user_id": "CASE-A", "text": "请检查新版本"}
    first = create(fields, idempotency_key="resident-todo")
    replay = create(fields, idempotency_key="resident-todo")
    assert first.status == replay.status == "committed", first.error
    assert replay.replayed and replay.instruction_id == first.instruction_id
    assert replay.result["resource_id"] == first.result["resource_id"]
    item, = owner_items("CASE-A")
    assert item["resource_id"] == first.result["resource_id"] and item["created_by"] == resident
    for bad in ({"text": "未指定 User"}, {"user_id": "missing", "text": "未知 User"}, {"user_id": "CASE-A", "text": "长" * 101}):
        assert create(bad).status == "failed"
    assert owner_items("CASE-A") == [item]
    with pytest.raises(PermissionError):
        todos.search_resources(resident, user_id="CASE-A")
    with pytest.raises(PermissionError):
        todos.create("sample_admin", "不能替他人添加", user_id="CASE-A")


def test_resident_updates_todo_only_with_target_user_permission(todo_isa, permissions):
    """资源 ID 决定待办归属；用户授权只允许 Resident 修改其本人的待办。"""
    from management_portal.resources import mailbox_todos as todos
    from tests.support.permission_test_support import Fact

    resident = "resident_111111111111"
    permissions.users("CASE-A", "CASE-B", category="intern")
    permissions.place(Fact("resident", resident))
    own = todos.create("CASE-A", "验证授权完成状态", user_id="CASE-A")
    foreign = todos.create("CASE-B", "其他用户的待办", user_id="CASE-B")
    def update(actor, identifier, **envelope):
        return todo_isa(actor, "UpdateResource", {"resource_id": identifier, "changes": {"completed": True}}, **envelope)
    identifier = own["resource_id"]
    assert update(resident, identifier, expected_version=1).error["code"] == "instruction.forbidden"
    assert not todos.get("CASE-A", identifier)["completed"]
    permissions.grant(resident, "CASE-A", "@admin")
    opts = {"idempotency_key": "complete-authorized-todo", "expected_version": 1}
    assert permissions.holds(resident, "@admin", "CASE-A")
    assert todos.get(resident, identifier) == own
    first, replay = update(resident, identifier, **opts), update(resident, identifier, **opts)
    assert first.status == replay.status == "committed", first.error
    assert replay.replayed and replay.instruction_id == first.instruction_id
    replayed = replay.result["resource"]["attributes"]
    assert replayed["resource_id"] == identifier and replayed["completed"] is True
    changed = first.result["resource"]["attributes"]
    assert changed["resource_id"] == identifier and changed["completed"] is True
    assert changed["created_by"] == "CASE-A" and changed["position"] == own["position"]
    assert update(resident, "mailbox_todo_000000000000", expected_version=1).error["code"] == "instruction.not_found"
    assert update(resident, foreign["resource_id"], expected_version=1).error["code"] == "instruction.forbidden"
    spoof = todo_isa(resident, "UpdateResource", {"user_id": "CASE-A", "resource_id": foreign["resource_id"],
                    "changes": {"completed": True}}, expected_version=1)
    assert spoof.status == "failed" and not todos.get("CASE-B", foreign["resource_id"])["completed"]
    assert update(resident, identifier).status == "failed"
    assert update("CASE-B", foreign["resource_id"], expected_version=1).status == "committed"
    permissions.grant("CASE-B", "CASE-A", "@admin")
    assert update("CASE-B", identifier, expected_version=2).error["code"] == "instruction.forbidden"
    assert todos.get("CASE-A", identifier) == changed


@pytest.mark.parametrize("new_name,mutates,streaming", [
    ("GetMailbox", False, False),
    ("UpdateMailboxItem", True, False),
    ("ClearMailbox", True, False),
    ("WatchMailbox", False, True),
])
def test_user_mailbox_command_contracts(new_name, mutates, streaming):
    """用户 Mailbox 指令声明与处理器契约

    :design-point:"""
    from management_portal.hatg.catalog import instruction_catalog

    catalog = instruction_catalog()
    declaration = catalog[new_name]
    assert declaration.owner == "web"
    assert (declaration.mutates, declaration.streaming) == (mutates, streaming)
    binding = web_isa.binding()
    assert new_name in (binding.streams if streaming else binding.handlers)

def test_user_and_resident_mailboxes_keep_distinct_instructions():
    """GetMailbox 按参数读取 User 或 Resident 的 Mailbox

    resident_id 与 user_id 必须且只能给一个：带 resident_id 由 SocietyService 读取 Resident 的待处理队列，
    带 user_id 由 Portal Web 读取这位 User 的对话与通知；related_resident_id 只用于 User Mailbox。

    :design-point:"""
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.society_service.isa import execution

    declaration = instruction_catalog()["GetMailbox"]
    assert declaration.owner == "web" and declaration.one_of == (("resident_id",), ("user_id",))
    assert declaration.owner_for({"resident_id": "resident_aaaaaaaaaaaa"}) == "lineage"
    assert declaration.owner_for({"user_id": "CASE-A", "related_resident_id": "resident_aaaaaaaaaaaa"}) == "web"
    assert web_isa.binding().handlers["GetMailbox"] is web_isa.get_user_mailbox
    assert execution.HANDLERS["GetMailbox"] is execution.get_mailbox
    with pytest.raises(InstructionError) as refused:
        execution.get_mailbox(SimpleNamespace(argument={"resident_id": "resident_aaaaaaaaaaaa",
                                                         "related_resident_id": "resident_bbbbbbbbbbbb"}.get))
    assert refused.value.code == "instruction.invalid_arguments"
    assert "UpdateMailboxItem" in web_isa.binding().handlers


def test_sections_and_pins_share_read_authority_without_changing_unread(isolated_portal_case):
    """Mailbox 分区与置顶共用阅读状态且置顶不改变未读

    :design-point:"""
    with isolated_portal_case():
        entries = [item("resident:old", at="2026-09-01T00:00:00Z"),
                   item("resident:new"), item("mention:post", "notice-board-mention"),
                   item("notification:notice", "lineage-notification"), item("chatroom:room", "chatroom")]
        for entry in entries:
            if entry["key"].startswith("resident:"):
                read_state.set_read("CASE-A", entry["key"], unread_value=True)
        before = index.decorate_entries(entries, read_state.load("CASE-A"))
        read_state.set_pinned("CASE-A", "resident:old", True)
        after = index.decorate_entries(entries, read_state.load("CASE-A"))
        assert after["entries"][0]["key"] == "resident:old"
        assert before["unread_count"] == after["unread_count"]
        assert after["sections"]["conversation"]["count"] == 3
        assert after["sections"]["notification"]["count"] == 2
        assert before["content_signature"] != after["content_signature"]
        read_state.dismiss("CASE-A", {entry["key"]: entry["updated_at"] for entry in after["entries"] if not entry["pinned"]})
        retained = index.decorate_entries(entries, read_state.load("CASE-A"))["entries"]
        assert [entry["key"] for entry in retained] == ["resident:old"]
        assert retained[0]["unread"]
        read_state.read_through("CASE-A", [entry["key"] for entry in retained])
        assert not index.decorate_entries(entries, read_state.load("CASE-A"))["entries"][0]["unread"]
        assert not any(entry["pinned"] for entry in index.decorate_entries(entries, read_state.load("sample_admin"))["entries"])


def test_pin_limit_is_atomic_and_disappeared_targets_release_their_slot(isolated_portal_case):
    """置顶数量上限原子执行且消失条目释放名额

    :importance: P1
    :design-point:
    """
    with isolated_portal_case():
        for position in range(50):
            read_state.set_pinned("CASE-A", f"resident:{position}", True)
        assert not read_state.set_pinned("CASE-A", "resident:0", True)
        with pytest.raises(ValueError, match="50"):
            read_state.set_pinned("CASE-A", "resident:overflow", True)
        read_state.retain_pins("CASE-A", {"resident:0"})
        read_state.set_pinned("CASE-A", "resident:overflow", True)
        assert read_state.load("CASE-A")["pinned_keys"] == ["resident:0", "resident:overflow"]


def test_old_pins_are_in_page_one_and_not_repeated_on_later_pages(monkeypatch, isolated_portal_case):
    """旧置顶条目进入首页且不会在后续页面重复

    :design-point:"""
    from management_portal.web import serve_management_portal as portal
    from management_portal.web import web_inbox

    with isolated_portal_case():
        old = item("resident:resident_111111111111", at="2026-09-01T00:00:00Z")
        new = item("resident:resident_222222222222")
        read_state.set_pinned("CASE-A", old["key"], True)
        monkeypatch.setattr(index, "build_entries_page", lambda actor, **kwargs: {
            "entries": [old] if kwargs["page_token"] else [new], "next_page_token": "next" if not kwargs["page_token"] else "",
            "paged": True, "page_size": 1,
        })
        monkeypatch.setattr(web_inbox, "_agent_conversation_entries", lambda actor, resident_ids: [old])
        monkeypatch.setattr(web_inbox, "_mailbox_source_entries", lambda actor: [])
        first = web_inbox._agent_conversation_payload("CASE-A", page_size=1)
        assert [entry["key"] for entry in first["entries"]] == [old["key"], new["key"]]
        assert web_inbox._agent_conversation_payload("CASE-A", page_size=1, page_token="next")["entries"] == []
        monkeypatch.setattr(web_inbox, "_agent_conversation_entries", lambda actor, resident_ids: [])
        web_inbox._agent_conversation_payload("CASE-A", page_size=1)
        assert read_state.load("CASE-A")["pinned_keys"] == []


def test_pin_instruction_rejects_notifications_and_missing_items(monkeypatch):
    """置顶指令拒绝通知与不存在的条目

    :design-point:"""
    monkeypatch.setattr(web_isa, "_inbox_entry", lambda *_: item("mention:p", "notice-board-mention"))
    with pytest.raises(InstructionError, match="通知不能置顶"):
        web_isa.pin_inbox_item(invocation(key="mention:p", pinned=True))
    monkeypatch.setattr(web_isa, "_inbox_entry", lambda *_: None)
    with pytest.raises(InstructionError, match="不存在"):
        web_isa.pin_inbox_item(invocation(key="resident:deleted", pinned=True))


def test_pin_source_failure_does_not_remove_pins(monkeypatch, isolated_portal_case):
    """置顶来源读取失败时保留已有置顶

    :design-point:"""
    from management_portal.web import serve_management_portal as portal
    from management_portal.web import web_inbox

    with isolated_portal_case():
        read_state.set_pinned("CASE-A", "chatroom:room", True)
        monkeypatch.setattr(index, "build_entries_page", lambda *a, **kw: {"entries": [], "next_page_token": "", "paged": True})
        monkeypatch.setattr(web_inbox, "_mailbox_source_entries", lambda actor: (_ for _ in ()).throw(RuntimeError("source unavailable")))
        with pytest.raises(RuntimeError, match="source unavailable"):
            web_inbox._agent_conversation_payload("CASE-A")
        assert read_state.load("CASE-A")["pinned_keys"] == ["chatroom:room"]


def test_node_menu_can_pin_a_visible_resident_without_conversation_or_read_side_effects(monkeypatch, isolated_portal_case):
    """节点 Menu 固定未交谈的 Resident，并保持未读状态

    验证未交谈或已清理的可见节点可固定到个人 Mailbox；固定跨刷新保持，取消固定移除无活动条目，访问限制与源服务故障不会破坏已有固定或已读记录。

    :design-point:
    """
    from management_portal.web.views import conversation_index_projection as projection
    from management_portal.web import serve_management_portal as portal
    from management_portal.web import web_inbox
    from management_portal.society_service.resident import protocol as resident_protocol

    resident_id = "resident_111111111111"
    key = f"resident:{resident_id}"
    visible = True
    activity = []
    reads = []

    def resident(exact, actor):
        reads.append((exact, actor))
        assert exact == resident_id
        if actor != "CASE-A" or not visible:
            raise PermissionError("not visible")
        return resident_protocol._resident_view(SimpleNamespace(
            resident_id=exact,
            record={"resident_id": exact, "title": "未交谈的节点", "lineage_id": "lineage_222222222222", "lineage_title": "科研团队"},
        ))

    def inbox_entry(actor, exact_key):
        return next((entry for entry in index.decorate_entries(
            index.build_entries(actor, resident_ids=[resident_id]), read_state.load(actor),
        )["entries"] if entry["key"] == exact_key), None)

    with isolated_portal_case():
        monkeypatch.setattr(resident_protocol, "_workspace_views", lambda *_: [])
        monkeypatch.setattr(resident_protocol.resident_backend, "execution_account_projection", lambda *_: {})
        monkeypatch.setattr(projection, "get_society_service", lambda: SimpleNamespace(resident=SimpleNamespace(
            get_resident=resident,
            get_resident_state=lambda *args: {"cursor": 7, "state": {"status": "idle", "intake_state": "open"}},
        )))
        monkeypatch.setattr(projection, "collect_entries", lambda **kwargs: list(activity))
        monkeypatch.setattr(projection, "get_avatar", lambda *_: {})
        monkeypatch.setattr(web_isa, "_inbox_entry", inbox_entry)
        monkeypatch.setattr(web_isa, "web", lambda _module: SimpleNamespace(
            _forget_cached_inbox=lambda *_: None,
            _publish_conversation_read_changes=lambda *a, **kw: None,
        ))
        assert inbox_entry("CASE-A", key) is None
        pinned = web_isa.pin_inbox_item(invocation(key=key, pinned=True))["item"]
        assert pinned["pinned"] and not pinned["unread"]
        assert pinned["title"] == "未交谈的节点"
        assert pinned["subtitle"] == "科研团队"
        assert pinned["resident_id"] == resident_id and pinned["cursor"] == 7
        assert "lineage_222222222222" in pinned["url"]
        assert unread_flags("CASE-A") == {key: False}
        assert index.build_entries("sample_admin", resident_ids=[resident_id]) == []
        assert index.build_entries("CASE-A", resident_ids=[]) == []

        # Refreshing the first Mailbox page retains this pin even without activity.
        monkeypatch.setattr(index, "build_entries_page", lambda *a, **kw: {"entries": [], "paged": True})
        monkeypatch.setattr(index, "unread_resident_entries", lambda *a: [])
        monkeypatch.setattr(web_inbox, "_mailbox_source_entries", lambda *_: [])
        assert web_inbox._agent_conversation_payload("CASE-A")["entries"][0]["key"] == key
        with monkeypatch.context() as unavailable:
            unavailable.setattr(projection, "resident_pin_entry", lambda *a: (_ for _ in ()).throw(RuntimeError("source unavailable")))
            with pytest.raises(RuntimeError, match="source unavailable"):
                web_inbox._agent_conversation_payload("CASE-A")
            assert read_state.load("CASE-A")["pinned_keys"] == [key]
        assert web_isa.pin_inbox_item(invocation(key=key, pinned=False))["item"] == {}
        assert index.build_entries("CASE-A", resident_ids=[resident_id]) == []

        # A conversation cleared from Mailbox can be pinned again without marking it read.
        activity.append({**item(key), "resident_id": resident_id})
        read_state.set_read("CASE-A", key, unread_value=True)
        read_state.dismiss("CASE-A", {key: activity[0]["updated_at"]})
        assert inbox_entry("CASE-A", key) is None
        read_state.set_read("CASE-A", key, unread_value=True)
        assert web_isa.pin_inbox_item(invocation(key=key, pinned=True))["item"]["pinned"]
        assert unread_flags("CASE-A") == {key: True}
        assert not read_state.row(read_state.load("CASE-A"), key)["dismissed_through"]
        web_isa.pin_inbox_item(invocation(key=key, pinned=False))
        activity.clear()

        visible = False
        with pytest.raises(InstructionError, match="不存在"):
            web_isa.pin_inbox_item(invocation(key=key, pinned=True))
        assert read_state.load("CASE-A")["pinned_keys"] == []
        assert reads and all(actor == "CASE-A" for _, actor in reads)


@pytest.mark.parametrize("mode", ["unread", "all"])
def test_clear_instruction_only_changes_selected_section(monkeypatch, mode):
    """清空 Mailbox 仅处理选定分区并保留整区清空时的置顶

    :design-point:"""
    calls = []
    entries = [{**entry, "unread": True} for entry in (
        item("resident:a"), {**item("resident:pin"), "pinned": True}, item("notice-board:n", "notice-board-mention"),
    )]
    monkeypatch.setattr(web_isa, "_inbox_entries", lambda actor: entries if mode == "all" else pytest.fail("unread must not page history"))
    monkeypatch.setattr(read_state, "load", lambda actor: {"rows": {
        entry["key"]: {"unread": True, "pinned": bool(entry.get("pinned")), "read_revision": 1, "dismissed_through": ""}
        for entry in entries
    }})
    monkeypatch.setattr(mailbox_sources, "sources", lambda: [])
    monkeypatch.setattr(web_isa, "web", lambda _module: SimpleNamespace(
        _clear_agent_conversations=lambda actor, **kwargs: calls.append(kwargs) or {
            "cleared_count": len(kwargs["entries"]), "items": []},
    ))
    monkeypatch.setattr(web_isa, "_access", lambda: SimpleNamespace(user=lambda _user: {"configured": True}))
    web_isa.clear_user_mailbox(invocation(user_id="CASE-A", mode=mode, section="notification"))
    assert [entry["key"] for entry in calls[0]["entries"]] == ["notice-board:n"]
    web_isa.clear_user_mailbox(invocation(user_id="CASE-A", mode=mode, section="conversation"))
    assert [entry["key"] for entry in calls[1]["entries"]] == (["resident:a"] if mode == "all" else ["resident:a", "resident:pin"])
    web_isa.clear_user_mailbox(invocation(user_id="CASE-A", mode=mode))
    assert [entry["key"] for entry in calls[2]["entries"]] == (
        ["resident:a", "notice-board:n"] if mode == "all" else ["resident:a", "resident:pin", "notice-board:n"]
    )


def test_watch_interprets_the_browser_contract_without_exposing_other_sources():
    """Mailbox 监听从浏览器变更提取键且过滤无关事件

    :design-point:"""
    keys, snapshot = web_isa.inbox_change_keys({
        "resident_events": [{"resident_id": "resident_a", "event_type": "resident.message.appended"},
                            {"resident_id": "resident_b", "event_type": "resident.activity.changed"}],
        "projection_changes": {"agent-conversation-index": {"current": ["unread"]}},
        "projection_details": {"agent-conversation-index": {"current": {"keys": ["notice:n"]}}},
    })
    assert keys == ["notice:n", "resident:resident_a"]
    assert not snapshot
    assert web_isa.inbox_change_keys({"projection_changes": {"agent-conversation-index": {"current": []}}}) == ([], True)


def test_watch_uses_authorized_browser_changes_and_resumable_checkpoints(monkeypatch):
    """Mailbox 监听按当前授权推送且支持游标恢复

    :design-point:"""
    from management_portal import notifications
    from management_portal.notifications.bus import NotificationHub

    hub = NotificationHub()
    monkeypatch.setattr(notifications, "get_notification_hub", lambda: hub)
    calls = []

    def authorized_payload(actor, batch, domains):
        calls.append((actor, domains))
        return {"resident_events": [notification.payload["event"] for notification in batch
                                    if notification.payload["actor"] == actor]}

    monkeypatch.setattr(web_isa, "web", lambda _module: SimpleNamespace(
        _portal_change_payload=authorized_payload, _PORTAL_ACCESS=SimpleNamespace(user=lambda name: {"configured": True})))
    monkeypatch.setattr(web_isa, "_inbox_entries", lambda *_: pytest.fail("WatchMailbox must not poll GetMailbox"))
    stream = web_isa.watch_inbox(invocation(user_id="CASE-A", timeout_seconds=1))
    first = next(stream)[0]
    assert first["snapshot_required"] and first["keys"] == []
    assert first["cursor"].startswith("mailbox-watch-v1:")
    stream.close()
    invalid_cursor = first["cursor"].rsplit(":", 1)[0] + ":invalid"
    with pytest.raises(InstructionError, match="无效的 WatchMailbox 游标"):
        next(web_isa.watch_inbox(invocation(user_id="CASE-A", after_cursor=invalid_cursor, timeout_seconds=1)))
    hub.publish("portal.resident.release.resident_private.events", {
        "actor": "sample_admin", "event": {"resident_id": "resident_private", "event_type": "resident.message.appended"}})
    hub.publish("portal.resident.release.resident_visible.events", {
        "actor": "CASE-A", "event": {"resident_id": "resident_visible", "event_type": "resident.message.appended"}})
    resumed = web_isa.watch_inbox(invocation(user_id="CASE-A", after_cursor=first["cursor"], timeout_seconds=1))
    change = next(resumed)[0]
    resumed.close()
    assert change["keys"] == ["resident:resident_visible"]
    assert not change["snapshot_required"]
    assert change["cursor"] != first["cursor"]
    assert calls == [("CASE-A", {"resident", "projection"})]
    # A restart or evicted cursor tells the consumer to re-read, never silently
    # advancing past changes it has not seen.
    monkeypatch.setattr(notifications, "get_notification_hub", lambda: NotificationHub())
    restarted = web_isa.watch_inbox(invocation(user_id="CASE-A", after_cursor=change["cursor"], timeout_seconds=1))
    assert next(restarted)[0]["snapshot_required"]
    restarted.close()
    gap_hub = NotificationHub(max_items=32)
    for position in range(40):
        gap_hub.publish("test", {"position": position})
    monkeypatch.setattr(notifications, "get_notification_hub", lambda: gap_hub)
    gapped = web_isa.watch_inbox(invocation(user_id="CASE-A", after_cursor=first["cursor"], timeout_seconds=1))
    assert next(gapped)[0]["snapshot_required"]
    gapped.close()


def test_muted_conversations_keep_unread_and_pins_but_leave_badge_summary(monkeypatch, isolated_portal_case):
    """Per-user mute persists through alerts/read/clear; unopened pages obey the same badge policy."""
    from management_portal.society_service.resident.view_projection import attach_viewer_state

    key = "resident:resident_111111111111"
    other = "resident:resident_222222222222"
    with isolated_portal_case():
        read_state.alert(["CASE-A", "sample_admin"], key, "first")
        read_state.alert(["CASE-A"], other, "second")
        before = read_state.read_rows("CASE-A", [key])[key]
        read_state.set_pinned("CASE-A", key, True)
        muted = read_state.set_muted("CASE-A", key, True)
        assert muted["unread"] and muted["pinned"] and muted["muted"]
        assert muted["read_revision"] > before["read_revision"]
        assert not read_state.read_rows("sample_admin", [key])[key]["muted"]
        read_state.alert(["CASE-A"], key, "third")
        payload = index.decorate_entries([item(key), item(other)], read_state.load("case-a"))
        assert payload["unread_count"] == 1
        assert payload["entries"][0]["muted"] and payload["entries"][0]["unread"]
        assert not payload["entries"][0]["attention_unread"]
        # The server's initial summary also covers Residents not loaded into the page.
        monkeypatch.setattr(index, "get_society_service", lambda: SimpleNamespace(resident=SimpleNamespace(
            list_resident_conversation_activity=lambda actor, ids: {"residents": [
                {"resident_id": rid, "actor_last_user_message_at": "2026-12-03"} for rid in ids]})))
        summary = index.mailbox_summary(index.unread_resident_entries("CASE-A", read_state.load("CASE-A")))
        assert summary["unread_count"] == 1
        assert [entry["key"] for entry in summary["entries"]] == [other]
        viewer = attach_viewer_state([{"resident_id": key.removeprefix("resident:")}], "CASE-A")[0]["viewer_state"]
        assert viewer["muted"] and viewer["unread"]
        read_state.set_muted("CASE-A", key, False)
        assert index.decorate_entries([item(key), item(other)], read_state.load("CASE-A"))["unread_count"] == 2
        read_state.set_muted("CASE-A", key, True)
        read_state.read_through("CASE-A", [key])
        assert read_state.read_rows("CASE-A", [key])[key]["muted"]
        read_state.set_pinned("CASE-A", key, False)
        read_state.dismiss("CASE-A", {key: "2026-11-04T00:00:00Z"})
        read_state.alert(["CASE-A"], key, "after-clear")
        row = read_state.read_rows("CASE-A", [key])[key]
        assert row["muted"] and row["unread"] and not row["dismissed_through"]


def test_mailbox_mute_instruction_validates_scope_and_notifies_other_browsers(monkeypatch, isolated_portal_case):
    """Mute changes only the authenticated viewer, rejects notifications, and publishes refreshed state."""
    events = []
    key = "resident:resident_111111111111"
    entries = [item(key), item("notification:notice", "lineage-notification")]
    monkeypatch.setattr(web_isa, "_inbox_entry", lambda actor, key: next((e for e in index.decorate_entries(
        entries, read_state.load(actor))["entries"] if e["key"] == key), None))
    monkeypatch.setattr(web_isa, "web", lambda _module: SimpleNamespace(
        _forget_cached_inbox=lambda actor: events.append(("cache", actor)),
        _publish_conversation_read_changes=lambda actor, keys, **kw: events.append(("publish", actor, keys))))
    with isolated_portal_case():
        read_state.alert(["CASE-A"], key, "one")
        from management_portal.hatg.contracts import InstructionCall, InstructionContext
        from management_portal.hatg.kernel import InstructionKernel
        from management_common.portal.database import portal_database
        kernel = InstructionKernel(web_isa.binding(), store=installed_instruction_store(portal_database(schema="mute_isa_test")), authorize=lambda *args: None)
        call = InstructionCall.from_payload({"instruction": "UpdateMailboxItem", "arguments": {"key": key, "muted": True}, "idempotency_key": "mute-test"})
        context = InstructionContext(caller="CASE-A", entry="web")
        first, replay = kernel.execute(call, context), kernel.execute(call, context)
        assert first.status == replay.status == "committed", first.error
        assert replay.replayed and replay.result["item"]["muted"]
        assert read_state.read_rows("CASE-A", [key])[key]["read_revision"] == first.result["item"]["read_revision"]
        result = first.result["item"]
        assert result["muted"] and result["unread"] and not result["attention_unread"]
        assert ("publish", "CASE-A", {key}) in events
        result = web_isa.mute_inbox_item(invocation(key=key, muted=False))["item"]
        assert not result["muted"] and result["attention_unread"]
        for bad_key, muted in (("notification:notice", True), ("resident:missing", True), (key, "false")):
            with pytest.raises(InstructionError):
                web_isa.mute_inbox_item(invocation(key=bad_key, muted=muted))
        assert not read_state.read_rows("CASE-A", [key])[key]["muted"]
