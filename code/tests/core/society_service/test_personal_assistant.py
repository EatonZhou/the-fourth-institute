"""Personal Family continuity, privacy, initialization and maintenance.

:module: lineage.team
:design: decision_bd5217d08c09, decision_44cf587c1721
"""
from __future__ import annotations

from management_portal.society_service.resident import prompt_domain as resident_prompt_domain
from tests.support.personal_assistant_test_support import personal
import pytest
from types import SimpleNamespace

from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, graph_state as lineage_graph_state, reads as lineage_reads, resident_nodes as lineage_resident_nodes; from management_portal.society_service import personal_assistant, personal_history, principal_hierarchy_domain; from management_portal.society_service.resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream, execution_domain as resident_execution_domain, protocol as resident_protocol
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401
from tests.support.family_familize_test_support import charters  # noqa: F401
from tests.support.personal_ama_provisioning_test_support import ui_state  # noqa: F401




@pytest.mark.empty_execution_registrations
@pytest.mark.parametrize("first_default", ["codex", "claude", "provider_api"])
def test_personal_family_can_precede_first_ai_account(tmp_path, future_creation_store, monkeypatch, capsys, first_default):
    """个人 Family 先保留输入，随后自动绑定订阅或使用明确选择的其他账号。"""
    from management_portal.execution.accounts import registrations as account_registrations, selection as account_selection
    from management_portal.society_service.resident import runtime_domain as resident_runtime_domain
    from management_portal.society_service.domain_ports import execution_port
    assert account_registrations.registrations() == []
    accounts = []
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    monkeypatch.setattr(account_selection, "observations", lambda: accounts)
    from management_portal.permission_system import personal_ama
    from management_portal.society_service import resource_client
    # The isolated resource boundary must expose the real personal-owner
    # descriptor for deliveries between the newly created Family roles.
    monkeypatch.setattr(personal_ama, "_DESCRIPTORS", SimpleNamespace(get=lambda rid:
        resource_client._resident_resource_projection(resident_catalog.get_catalog().get(rid))["descriptor"]))
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    graph = lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")
    family = next(b for b in graph["function_blocks"] if b.get("family"))["family"]
    from management_portal.society_service.resident import execution_work as resident_execution_work
    steward = resident_catalog.get_catalog().get(family["steward"])
    job = resident_execution_work.read(steward)
    assert job["business_ref"] == "duty/family-organization"
    message = resident_conversation_stream.get_repository().message(
        family["steward"], job["user_message_id"])
    assert message["author_id"] == family["facade"]
    for rid in [ama["resident_id"], *(family[r] for r in ("facade", "router", "steward"))]:
        record = resident_catalog.get_catalog().get(rid)
        assert record["backend_route_id"] == ""
        settings = resident_runtime_domain.read_resident_runtime_settings(record)
        assert not settings.get("backend_role")
        assert not settings.get("model")
    assert principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer") == assistant
    # Background recovery must accept the same unconfigured installation as
    # registration, without abandoning other Residents' accepted work.
    from management_portal.society_service.family import role_intake as family_quota; from management_portal.society_service.resident import domain as resident_domain
    from management_portal.society_service.coordinator import LineageCoordinator
    starts = []
    monkeypatch.setattr(resident_execution_domain, "start_resident_continuation", lambda record, cid:
                        starts.append((record["resident_id"], cid)))
    coordinator = LineageCoordinator(
        resume_residents=resident_execution_domain.resume_pending_resident_executions,
        resume_resident=resident_execution_domain.resume_resident_execution,
        reconcile_all=lambda: {}, reconcile_lineage=lambda _: {},
    )
    for _ in range(2):
        coordinator._recover_resident(family["steward"])
        coordinator._recover()
        assert coordinator.snapshot()["last_error"] == ""
        assert coordinator.snapshot()["last_recovery"]["errors"] == 0
        assert resident_execution_work.read(steward) == job
    assert starts == []
    availability = family_quota.role_availability(steward)
    assert availability["status"] == "unavailable"
    assert "配置" in availability["reason"] and "原任务已保留" in availability["reason"]
    assert "coordinator failed" not in capsys.readouterr().err

    from management_portal.execution.accounts import backends

    def register_backend(payload, actor):
        row = account_registrations.create_registration(payload, actor)
        backends.account_registered(row, actor, [actor])

    if first_default == "codex":
        from management_portal.society_service.resident.default_backend import configuration

        for key in ("blocked", "denied", "exhausted", "ready"):
            register_backend({
                "account_id": key, "provider": "codex", "kind": "subscription_login",
                "route_id": key, "config": {"account_dir": str(tmp_path / key)},
            }, "newcomer")
            accounts.append({"account_id": key, "provider": "codex", "backend_route_id": key,
                             "kind": "subscription_login", "login_state": "logged_in",
                             "quota_reserve": {"used_up": key == "exhausted"}})
        monkeypatch.setattr(backends, "usable", lambda principal, rows: [
            row for row in rows if row["account_id"] != ("blocked" if principal == "newcomer" else "denied")])
        assert family_quota.role_availability(steward)["status"] == "available"
        assert configuration(steward, {"backend_session_id": "existing"}) is None
        assert configuration({**steward, "backend_route_id": "manual"}, {}) is None
        for group in ({}, {**steward["family"], "role": "member"}):
            assert configuration({**steward, "family": group}, {})["backend_route_id"] == "ready"

        project = resident_domain.register_resident({
            "title": "Project assistant", "project_id": "project_test", "mode": "new_session",
        }, "newcomer")
        rid = project["resident_id"]
        with monkeypatch.context() as project_patch:
            project_patch.setattr(backends, "usable", lambda principal, rows: [
                row for row in rows if principal == rid and row["account_id"] == "ready"])
            resident_domain.deliver_resident_message_content(rid, "newcomer", "hello")
            coordinator._recover_resident(rid)
            assert starts[-1][0] == rid
            assert resident_catalog.get_catalog().get(rid)["backend_route_id"] == "ready"
        coordinator._recover_resident(family["steward"])
        assert starts[-1][0] == family["steward"]
        assert resident_execution_work.read(steward)["user_message_id"] == job["user_message_id"]
        for rid in (family["router"], ama["resident_id"], family["steward"]):
            record = resident_catalog.get_catalog().get(rid)
            resident_execution_domain.bind_before_execution(record, "newcomer")
            assert resident_catalog.get_catalog().get(rid)["backend_route_id"] == "ready"
        return

    # A separately configured Lineage still resumes. These are isolated test
    # registrations and account observations, with no credentials or model IO.
    register_backend({"account_id": "claude_fixture", "provider": "claude",
        "kind": "subscription_login", "route_id": "claude_fixture",
        "config": {"account_dir": str(tmp_path / "accounts" / "claude_fixture"), "models": [{"id": "sonnet"}], "default_model": "sonnet"}}, "newcomer")
    accounts.append({"account_id": "claude_fixture", "provider": "claude", "backend_route_id": "claude_fixture",
                     "kind": "subscription_login", "login_state": "logged_in",
                     "quota_reserve": {"status": "available", "fresh": True, "remaining": 80,
                                       "windows": [{"remaining_percent": 80}]},
                     "selection_catalog": {"fresh": True, "default_model": "sonnet", "models": ["sonnet"]}})
    other = resident_domain.register_resident({"title": "Independent work", "project_id": "project_test", "backend": "claude",
        "backend_route_id": "claude_fixture", "mode": "new_session"}, "newcomer")
    resident_domain.deliver_resident_message_content(other["resident_id"], "newcomer", "independent input")
    coordinator._recover()
    assert coordinator.snapshot()["last_recovery"]["errors"] == 0
    assert [rid for rid, _ in starts] == [other["resident_id"]]
    assert resident_execution_work.read(steward) == job

    # Explicitly choosing an execution account releases the original organization input.
    route = "claude_fixture"
    if first_default == "provider_api":
        register_backend({"account_id": "deepseek_only", "provider": "provider_api",
            "kind": "api_profile", "config": {"api_id": "deepseek_test"}}, "newcomer")
        accounts.append({"account_id": "deepseek_only", "provider": "deepseek_test", "backend_route_id": "",
                         "kind": "api_profile", "billing_account_id": "deepseek_test", "status": "ok",
                         "quota_reserve": {"status": "available", "fresh": False, "remaining": None,
                                           "close_threshold": {"metric": "balance", "value": 0}}})
        route = "deepseek_test"
    from management_portal.society_service.resident.record_domain import save_resident_record
    steward.update(backend=first_default, backend_route_id=route)
    save_resident_record(steward, commit_configuration=True)
    coordinator._recover_resident(family["steward"])
    assert coordinator.snapshot()["last_error"] == ""
    assert starts[-1][0] == family["steward"]
    assert resident_execution_work.read(steward)["user_message_id"] == job["user_message_id"]
    # The API identifier in the Resident is a provider, not a native account route.
    resident_execution_domain.bind_before_execution(steward, "newcomer")
    bound = resident_catalog.get_catalog().get(family["steward"])
    assert resident_execution_work.read(bound)["user_message_id"] == job["user_message_id"]


def test_personal_initialization_is_private_and_resumable(personal):
    """个人助手初始化幂等，内部角色保持私有并退出发现候选"""
    ama, assistant = personal
    graph = lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")
    family = next(b for b in graph["function_blocks"] if b.get("family"))["family"]
    assert graph["title"] == personal_assistant.TITLE
    assert graph["leader_resident_id"] == assistant["resident_id"]
    assert family["members"] == [ama["resident_id"]]
    assert family["personal_ama_id"] == ama["resident_id"]
    keys = {e["key"] for e in next(b for b in graph["function_blocks"] if b.get("family"))["elements"]}
    assert not keys.intersection({"summary_timer", "summary_rollup", "request_summary", "notify_periodic_review"})
    assert "review_personal_activity" not in keys
    from management_portal.society_service.resident import access as resident_access
    for rid in [ama["resident_id"], *(family[r] for r in ("facade", "router", "steward"))]:
        record = resident_catalog.get_catalog().get(rid)
        assert record["personal_owner_id"] == "newcomer"
        assert resident_access.resident_visible_to_actor(record, "newcomer")
        assert not resident_access.resident_visible_to_actor(record, "CASE-A")
    again = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    assert again == assistant
    assert lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")["revision"] == graph["revision"]
    assert principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")["resident_id"] == ama["resident_id"]
    assert lineage_graph_state.read_cell(assistant["lineage_id"], personal_assistant.preferences_key(resident_catalog.get_catalog().get(assistant["resident_id"])["family"]["family_id"]))["value"] == {"preferences": [], "my_teams": []}
    from management_portal.society_service.resident_context.source import LineageResidentSource
    assert not LineageResidentSource().external_resident_ids([ama["resident_id"], family["facade"], family["router"], family["steward"]])


def test_custom_title_and_history_branch_remain_outside_family(future_creation_store, charters):
    """保留用户命名与历史分支，只纳入当前 AMA"""
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    lineage_id = ama["lineage_id"]
    branch = lineage_resident_nodes.create_lineage_resident(lineage_id, {"title": "July–August"}, "newcomer")["resident"]["resident_id"]
    def rename(body):
        body["title"] = "My own title"
        return {}
    lineage_graph_edits.commit_lineage_edit(lineage_id, "newcomer", rename, reason="customize")
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    graph = lineage_reads.get_lineage(lineage_id, "newcomer")
    assert graph["title"] == "My own title"
    assert branch not in next(b for b in graph["function_blocks"] if b.get("family"))["family"]["members"]
    assert assistant["resident_id"] != ama["resident_id"]


def test_entry_is_named_after_its_owner_once_and_the_name_is_public(personal, monkeypatch):
    """个人入口以“<用户> 的 AMA”命名，已自定义的名字不被覆盖，名字对其他用户可见"""
    from management_portal.web import personal_ama
    from management_portal.permission_system import personal_ama as ama_permissions
    from management_portal.identity.presentation_store import get_portal_ui_state_store
    from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
    def descriptor(_store, rid):
        # The fixture registers no descriptors; project the catalog record as registration does.
        record = resident_catalog.get_catalog().get(rid)
        return {"title": record["title"], "attributes": {"personal_owner_id": record.get("personal_owner_id", "")}}
    monkeypatch.setattr(CollaborationDescriptorStore, "get", descriptor)
    monkeypatch.setattr(CollaborationDescriptorStore, "resident_descriptors",
                        lambda store, ids: {rid: descriptor(store, rid) for rid in ids})
    monkeypatch.setattr(ama_permissions, "_OWNERS", {})
    ama, assistant = personal
    graph = lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")
    family = next(b for b in graph["function_blocks"] if b.get("family"))["family"]
    facade = family["facade"]
    assert resident_catalog.get_catalog().get(facade)["title"] == principal_hierarchy_domain.personal_ama_title("newcomer")
    store = get_portal_ui_state_store()
    store.put("newcomer", personal_ama.NAMESPACE, personal_ama.KEY, {"resident_id": ama["resident_id"], "lineage_id": ama["lineage_id"]})
    store.put("newcomer", personal_assistant.NAMESPACE, personal_ama.KEY, {"resident_id": facade, "lineage_id": assistant["lineage_id"]})
    assert ama_permissions.owner_of(facade) == "newcomer"
    assert personal_ama.public_entry_title(facade) == "newcomer 的 AMA"
    assert personal_ama.public_entry_title(family["router"]) == ""
    assert personal_ama.public_entry_title(ama["resident_id"]) == ""  # the facade is the entry now
    lineage_resident_nodes.rename_lineage_resident(assistant["lineage_id"], {"resident_id": facade, "title": "Dolty"}, "newcomer")
    principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    assert resident_catalog.get_catalog().get(facade)["title"] == "Dolty"
    assert personal_ama.public_entry_title(facade) == "Dolty"


def _append(rid, number, *, role="user", text="message"):
    mid = f"msg_{number:032x}"
    repository = resident_conversation_stream.get_repository()
    repository.append_message(rid, {"message_id": mid, "role": role, "author_id": "newcomer" if role == "user" else rid,
                                   "created_at": "2026-10-16T10:00:00Z", "content_parts": [{"type": "text", "text": text}]})
    return mid


def test_history_pages_preserve_ids_and_quotes_exclude_later_direct_chat(future_creation_store, charters):
    """历史分页保留消息身份，引用回交 AMA，迁移后直接对话不投影"""
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    old = [_append(ama["resident_id"], i, role="agent" if i % 2 == 0 else "user") for i in range(1, 7)]
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    facade = resident_catalog.get_catalog().get(assistant["resident_id"])
    later = _append(ama["resident_id"], 8, text="must stay private to direct AMA chat")
    page = resident_protocol.get_resident_conversation_snapshot(facade["resident_id"], "newcomer", history_limit=2)
    seen = [m["message_id"] for m in page["messages"]]
    while page["next_page_token"]:
        page = resident_protocol.get_conversation_messages(facade["resident_id"], "newcomer", page["next_page_token"], limit=2)
        assert all(m["family_history"]["resident_id"] == ama["resident_id"] for m in page["messages"])
        seen = [m["message_id"] for m in page["messages"]] + seen
    assert seen == old
    assert later not in seen
    assert personal_history.message(facade, later) is None
    from management_portal.society_service import message_quotes
    for mid in old:
        quote = message_quotes.accept(facade, {"message_id": mid}, reader="newcomer", message_id="msg_" + "f" * 32)
        assert quote["message_id"] == mid
        assert family_facade.quoted_member(facade, {"quote": quote}) == ama["resident_id"]
    with pytest.raises(ValueError):
        personal_history.page(facade, "personal-history:9999999", limit=2)


def test_clearing_facade_stops_personal_history_without_clearing_ama(future_creation_store, charters, monkeypatch):
    """清空门面后快照、分页及引用不再回填 AMA 历史，原 AMA 消息仍保留。"""
    from management_portal.society_service import message_quotes; from management_portal.society_service.resident import domain as resident_domain, lifecycle_steps_domain as resident_lifecycle_steps_domain, session_backend_domain as resident_session_backend_domain

    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    old = [_append(ama["resident_id"], i) for i in range(1, 5)]
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    rid = assistant["resident_id"]
    _append(rid, 6)
    before = resident_protocol.get_resident_conversation_snapshot(rid, "newcomer", history_limit=2)
    stale_token = before["next_page_token"]
    assert stale_token.startswith(personal_history.TOKEN_PREFIX)
    assert any(m.get("family_history") for m in before["messages"])

    monkeypatch.setattr(resident_session_backend_domain, "run_backend_session_operation", lambda **kwargs: {})
    monkeypatch.setattr(resident_execution_domain, "resume_resident_execution", lambda _resident_id: None)
    result = resident_domain.reset_resident_context(rid, "newcomer")
    # Even while the facade's archive is finishing, an old pagination token
    # must no longer reopen the member's pre-Familize history.
    with pytest.raises(ValueError, match="Invalid personal history page token"):
        resident_protocol.get_conversation_messages(rid, "newcomer", stale_token, limit=2)
    assert resident_lifecycle_steps_domain.resume_resident_lifecycle_operation(result["operation_id"])
    empty = resident_protocol.get_resident_conversation_snapshot(rid, "newcomer", history_limit=2)
    assert empty["messages"] == []
    assert not empty["next_page_token"]
    assert "family_history" not in empty

    facade = resident_catalog.get_catalog().get(rid)
    assert facade["context_reset_at"]
    assert personal_history.message(facade, old[0]) is None
    with pytest.raises(ValueError, match="被引用的消息不在这段对话中"):
        message_quotes.accept(facade, {"message_id": old[0]}, reader="newcomer", message_id="msg_" + "f" * 32)
    originals = resident_protocol.get_resident_conversation_snapshot(ama["resident_id"], "newcomer", history_limit=10)
    assert [m["message_id"] for m in originals["messages"]] == old

    new = [_append(rid, i) for i in range(7, 10)]
    page = resident_protocol.get_resident_conversation_snapshot(rid, "newcomer", history_limit=2)
    assert [m["message_id"] for m in page["messages"]] == new[1:]
    page = resident_protocol.get_conversation_messages(rid, "newcomer", page["next_page_token"], limit=2)
    assert [m["message_id"] for m in page["messages"]] == new[:1]
    assert not page["next_page_token"]
    assert "family_history" not in page


def test_personal_instructions_keep_user_customization_and_refresh_each_turn(personal, monkeypatch):
    """个人行为每轮刷新并保留用户定制，压缩后仍按相同时机注入"""
    ama, assistant = personal
    record = resident_catalog.get_catalog().get(ama["resident_id"])
    monkeypatch.setattr(resident_prompt_domain, "resident_agents_instruction_block", lambda record: "用户自己的语气")
    instructions = resident_prompt_domain.resident_system_instructions(record, {}, settings={})
    personal = [p for p in instructions.parts if p.name == "personal_assistant"]
    assert len(personal) == 1 and personal[0].timing == "every_turn"
    assert "portal-resident-handoff" in personal[0].content
    assert "reply_to_message_id" in personal[0].content
    assert any("用户自己的语气" in p.content for p in instructions.parts)
    from management_portal.execution.injection_plan import plan_injection
    for first, compacted in ((True, ""), (False, ""), (False, "2026-10-16T11:00:00Z")):
        planned = plan_injection(instructions.parts, "hello", generation=True, first_injection=first,
                                 injected_at="2026-10-16T10:00:00Z", compacted_at=compacted)
        assert "personal_assistant" in planned.attached_parts


@pytest.mark.parametrize("active,reviewed,expected", [(False, False, "inactive"), (True, True, "unchanged"), (True, False, "requested")])
def test_family_review_only_calls_model_after_completed_work(personal, monkeypatch, active, reviewed, expected):
    """周期回顾只在出现未回顾的已完成工作时唤醒 steward"""
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    ama, assistant = personal
    rid, mid = ama["resident_id"], "msg_" + "a" * 32
    repo = get_repository()
    database = get_lineage_data_store().database
    graph = lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")
    block = next(b for b in graph["function_blocks"] if b.get("family"))
    family = block["family"]
    from management_portal.society_service import background_tasks as jobs
    from management_portal.society_service.family import maintenance_store
    from management_portal.society_service.publication_tasks import run_inline
    import json
    key = (block["id"], rid, mid, "review")
    if active:
        repo.commit_user_message(rid, {"message_id": mid, "role": "user", "author_id": "newcomer",
                                       "content_parts": [{"type": "text", "text": "本轮活动"}]})
        repo.set_input_state(rid, mid, "queued")
        repo.set_input_state(rid, mid, "completed")
    # Advance the review deadline only. Other duties retain their receipts.
    database.write(lambda c: maintenance_store.wake(c, key))
    notices = []

    def deliver(context, target, ref, message, policy="enqueue_and_trigger"):
        assert context["facade"] == family["facade"]
        assert (target, ref) == (family["steward"], "family-review")
        assert assistant["resident_id"] in message["content_parts"][0]["text"]
        notices.append(message["message_id"])
        repo.set_input_state(target, message["message_id"], "queued")

    monkeypatch.setattr(maintenance, "send", deliver)
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {
        key: {"state": {"work_state": "idle", "intake_state": "open"}} for key in ids})
    def run_review():
        with database.read() as c:
            activity = jobs.current(c, jobs.DUTY, key)
        if activity:
            assert run_inline(jobs.DUTY, activity["task_id"], maintenance.run)
        with database.read() as c:
            scheduled = c.execute(
                f"SELECT task_id FROM {jobs.table()} WHERE kind=%s AND subject=%s "
                "AND payload->'key'->>3='review_notice' AND state='queued'",
                (jobs.DUTY, block["id"]),
            ).fetchall()
        for task in scheduled:
            assert run_inline(jobs.DUTY, task["task_id"], maintenance.run)
    if reviewed:
        run_review()
        assert len(notices) == 1
        notices.clear()
    run_review()
    assert len(notices) == (1 if expected == "requested" else 0)
    with database.read() as c:
        activity = c.execute(f"SELECT result_ref FROM {jobs.table()} WHERE kind=%s AND subject=%s "
                             "AND payload->'key'=%s", (jobs.DUTY, block["id"], json.dumps(key))).fetchall()
    assert [row["result_ref"]["status"] for row in activity] == (["reviewed"] if active else [])


def test_retry_after_partial_role_creation_reuses_roles(future_creation_store, charters, monkeypatch):
    """初始化中途失败后复用已建角色，不重复创建"""
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    create = lineage_resident_nodes.create_lineage_resident
    failed = False
    created = []
    def interrupted(lineage_id, payload, actor):
        nonlocal failed
        result = create(lineage_id, payload, actor)
        created.append(result["resident"]["resident_id"])
        if not failed and payload["creation_key"].endswith(":steward"):
            failed = True
            raise RuntimeError("role publication interrupted")
        return result
    monkeypatch.setattr(lineage_resident_nodes, "create_lineage_resident", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    result = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    assert created[0] == created[2] == result["resident_id"]
    graph = lineage_reads.get_lineage(ama["lineage_id"], "newcomer")
    assert len(graph["nodes"]) == 4


def test_explicit_discovery_cannot_include_personal_family(personal):
    """显式指定搜索范围也不能将私人 Family 放入候选"""
    from management_portal.society_service.resident_context.service import ResidentContext
    from management_portal.society_service.resident_context.source import LineageResidentSource
    ama, assistant = personal
    documents = [{"resident_id": rid} for rid in (ama["resident_id"], assistant["resident_id"], "resident_ffffffffffff")]
    context = ResidentContext(store=SimpleNamespace(documents=lambda ids: documents), source=LineageResidentSource())
    assert context._discovery_documents([d["resident_id"] for d in documents]) == documents[-1:]


def test_preference_updates_survive_login_and_router_reads_them(personal):
    """个人偏好跨登录保留，Router 指南提供按需查询入口而不预加载偏好"""
    from tests.support.family_router_script_test_support import _run, MEMBERS, ROUTER, FACADE
    from management_portal.society_service.family.definition import FAMILY_ROUTER_SCRIPT
    ama, assistant = personal
    key = personal_assistant.preferences_key(resident_catalog.get_catalog().get(assistant["resident_id"])["family"]["family_id"])
    preference = {"preferences": [{"topic": "代码", "resident_id": "resident_ffffffffffff"}], "my_teams": []}
    lineage_graph_state.update_cell(assistant["lineage_id"], key, preference)
    principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    assert lineage_graph_state.read_cell(assistant["lineage_id"], key)["value"] == preference
    inputs = {"arguments": {"members": MEMBERS, "router": ROUTER, "lineage_id": assistant["lineage_id"],
                             "preferences_key": key, "corrections_key": "corrections"},
              "event": {"payload": {"resident_id": FACADE, "message_id": "msg_123", "relay_depth": 0}}}
    results = {"GetRelayContext": {"request": {"author_id": "newcomer", "content_parts": [{"type": "text", "text": "继续"}]}},
               "GetResidentSummaries": {"summaries": []}, "ListResidentStates": {"states": []},
               "ListRecentRounds": {"rounds": []}, "DeliverMessage": {"message_id": "msg_route"},
               "GetSharedState": lambda args: {"value": preference if args["key"] == key else []}}
    inputs["arguments"]["arrival_request"] = results.pop("GetRelayContext")["request"]
    outcome, calls = _run(FAMILY_ROUTER_SCRIPT, inputs, results)
    assert outcome.status == "succeeded"
    sent = next(args for name, args in calls if name == "DeliverMessage")
    assert sent["resident_id"] == ROUTER and sent["business_ref"] == f"family-route/{FACADE}/message/msg_123"
    assert not any(name == "GetSharedState" for name, _ in calls)
    from management_portal.society_service.family import tasks as family_tasks
    from management_portal.society_service.resident.record_domain import find_resident as _find_resident
    from management_portal.society_service.lineage import reads as lineage_reads
    body = lineage_reads.get_lineage(assistant["lineage_id"], "newcomer")
    block = next(b for b in body["function_blocks"] if b.get("family", {}).get("facade") == assistant["resident_id"])
    _, _, guide = family_tasks.guide(_find_resident(block["family"]["router"]))
    assert key in guide and 'scope="out"' in guide
    assert "默认 AMA" not in guide and "不因新话题要求招募" not in guide
    assert "resident_ffffffffffff" not in guide


def test_input_scoped_snapshot_never_includes_personal_history(personal):
    """单请求授权的对话快照不附带私人历史"""
    from management_portal.society_service.resident import input_scope as resident_input_scope
    ama, assistant = personal
    mid = "msg_" + "c" * 32
    repo = resident_conversation_stream.get_repository()
    repo.accept_user_message(assistant["resident_id"], {"message_id": mid, "role": "user", "author_id": "newcomer",
        "content_parts": [{"type": "text", "text": "only this request"}], "created_at": "2026-10-16T12:00:00Z"})
    repo.set_input_state(assistant["resident_id"], mid, "queued")
    resident_input_scope.register(resident_id=assistant["resident_id"], message_id=mid, actor="newcomer", profile={})
    result = resident_protocol.get_resident_conversation_snapshot(assistant["resident_id"], "newcomer", input_message_id=mid)
    assert "family_history" not in result
    assert all("family_history" not in m for m in result["messages"])


def test_login_keeps_ama_entry_and_recovers_family_failure(ui_state, monkeypatch):
    """登录保留原 AMA 入口，Family 失败后重试建立独立关联"""
    from management_portal.web import personal_ama; from management_portal import society_service
    ui_state.put("newcomer", personal_ama.NAMESPACE, "primary", {"resident_id": "resident_aaaaaaaaaaaa"})
    attempted = []
    def assistant(username, ama_id, actor):
        attempted.append((username, ama_id, actor))
        if len(attempted) == 1:
            raise RuntimeError("temporary failure")
        return {"resident_id": "resident_bbbbbbbbbbbb", "lineage_id": "lineage_aaaaaaaaaaaa", "family_id": "family_aaaaaaaaaaaa"}
    monkeypatch.setattr(society_service, "get_society_service", lambda: SimpleNamespace(lineage=SimpleNamespace(
        ensure_personal_ama=lambda *args: {"resident_id": "resident_cccccccccccc", "lineage_id": "lineage_aaaaaaaaaaaa"},
        ensure_personal_assistant=assistant)))
    assert personal_ama.provision_account("newcomer") == {"error": "temporary failure"}
    assert ui_state.get("newcomer", personal_assistant.NAMESPACE, "primary") is None
    assert personal_ama.provision_account("newcomer")["personal_assistant"]["resident_id"] == "resident_bbbbbbbbbbbb"
    assert attempted == [("newcomer", "resident_aaaaaaaaaaaa", "newcomer")] * 2
    assert ui_state.get("newcomer", personal_ama.NAMESPACE, "primary")["value"] == {"resident_id": "resident_aaaaaaaaaaaa"}
    assert ui_state.get("newcomer", personal_assistant.NAMESPACE, "primary")["value"]["presentation"] == {"kind": "personal-assistant"}


def test_session_retries_an_unavailable_entry_before_provisioning(ui_state, monkeypatch):
    from unittest.mock import Mock
    from management_portal.web import personal_ama

    user = "session-read-retry"
    setup = Mock(return_value={})
    monkeypatch.setattr(personal_ama, "provision_account", setup)
    monkeypatch.setattr(personal_ama, "_session_next_attempt", {})
    with monkeypatch.context() as temporary:
        temporary.setattr(ui_state, "get", Mock(side_effect=OSError("storage unavailable")))
        worker = personal_ama.provision_session(user)
        worker.join(timeout=5)
        assert not worker.is_alive()
    setup.assert_not_called()
    assert personal_ama.provision_session(user) is None
    assert 0 < personal_ama._session_next_attempt[user] - personal_ama.time.monotonic() <= personal_ama.SESSION_RETRY_SECONDS
    personal_ama._session_next_attempt[user] = 0
    worker = personal_ama.provision_session(user)
    worker.join(timeout=5)
    setup.assert_called_once_with(user)
