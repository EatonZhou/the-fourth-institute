"""Current authenticated input, Resident switch, sender proof, real Family relay and atomic lifetime.

:module: resident.identity
:importance: P1
:design: decision_1e2eb869bc10, decision_b820faf42218, decision_22227d0ad075
"""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
import hashlib
import json

import pytest

from management_common.principal.principal_core import mailbox_origin, message_origin
from management_portal import permission_system
from management_portal.execution import execution_inputs
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.permission_system import inline
from management_portal.society_service.resident import (
    conversation_stream as resident_conversation_stream,
    execution_work as resident_execution_work,
    runtime_domain as resident_runtime_domain,
    turn_scope as resident_turn_scope,
    work_origin,
)
from management_portal.society_service.isa import conversation
from tests.support.resident_execution_test_support import resident_record  # noqa: F401
from tests.support.permission_test_support import permissions, Fact  # noqa: F401


TEXT = "请把附图中的参数整理到项目文档里。"
MESSAGE = "msg_" + "a" * 32
EXECUTION = "execution-" + "a" * 24
REQUEST = {"a": "@contributor", "resource_id": "decision_123456789abc"}


def set_request_permission_switch(record, enabled: bool) -> None:
    settings = resident_runtime_domain.read_resident_runtime_settings(record)
    resident_runtime_domain.write_resident_runtime_settings(
        record, {**settings, "allow_request_permission": enabled},
    )


@pytest.fixture
def active(resident_record, permissions, monkeypatch, request):
    resident = resident_record["resident_id"]
    permissions.users("lender", category="intern")
    permissions.place(Fact("resident", resident))
    permissions.place(
        Fact("project", "AuthorizationFixture"),
        Fact("decision", REQUEST["resource_id"], {"project": "AuthorizationFixture"}),
    )
    permissions.grant("lender", REQUEST["resource_id"])
    assert not permissions.holds(resident, REQUEST["a"], REQUEST["resource_id"])
    # Default setting is ON so RequestPermission works unless explicitly turned off.
    assert resident_runtime_domain.read_resident_runtime_settings(resident_record)["allow_request_permission"] is True
    repository = resident_conversation_stream.get_repository()
    message = {
        "message_id": MESSAGE,
        "role": "user",
        "author_id": "lender",
        "origin": message_origin("lender", channel=getattr(request, "param", "")),
        "content_parts": [{"type": "text", "text": TEXT}],
    }
    repository.accept_user_message(resident, message)
    job = {
        "execution_id": EXECUTION,
        "user_message_id": MESSAGE,
        "actor": "lender",
        "input_message": message,
        "submitted_at": "2026-11-03T00:00:00Z",
    }
    resident_execution_work.write(resident_record, job)
    agent = get_agent_data_store()
    agent.begin_execution(
        execution_id=EXECUTION,
        agent_id=resident,
        actor_ref="lender",
        provider="codex",
        started_at="2026-11-03T00:00:00Z",
    )
    execution_inputs.attach(agent, EXECUTION, [{"message_id": MESSAGE, "role": "primary"}])
    repository.set_input_state(resident, MESSAGE, "running")
    calls = []
    real_request = permission_system.request_permission

    def sign(connection, **facts):
        calls.append(facts)
        return real_request(connection, **facts)

    monkeypatch.setattr(permission_system, "request_permission", sign, raising=False)
    arguments = {"credentials": [REQUEST]}
    inv = SimpleNamespace(caller=resident, context=SimpleNamespace(execution_id=EXECUTION), argument=arguments.get)
    return SimpleNamespace(
        resident=resident,
        record=resident_record,
        job=job,
        repository=repository,
        arguments=arguments,
        inv=inv,
        calls=calls,
        sign=sign,
        agent=agent,
        permissions=permissions,
    )


def save(active):
    resident_execution_work.write(active.record, active.job)


def loans(active):
    return permission_system.manage("GetEffectivePermissions", {"principal_id": active.resident}, actor="lender")["temporary"]


def test_switch_defaults_on_and_controls_request_permission_immediately(active):
    assert resident_runtime_domain.read_resident_runtime_settings(active.record)["allow_request_permission"] is True
    set_request_permission_switch(active.record, False)
    with pytest.raises(PermissionError, match="portal-question"):
        conversation.request_permission(active.inv)
    assert not active.calls and not loans(active)
    set_request_permission_switch(active.record, True)
    granted = conversation.request_permission(active.inv)
    assert granted["credentials"] and not granted["replayed"]
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])
    # Turning the switch back off blocks subsequent RequestPermission calls immediately.
    set_request_permission_switch(active.record, False)
    with pytest.raises(PermissionError, match="portal-question"):
        conversation.request_permission(active.inv)


def test_turn_scope_prompt_reflects_permission_request_switch(active):
    scope = {"principal_id": active.resident, "source_principal_id": "lender", "paths": []}
    off_prompt = resident_turn_scope.context_prompt(scope, active.job, "/tmp", allow_request_permission=False)
    on_prompt = resident_turn_scope.context_prompt(scope, active.job, "/tmp", allow_request_permission=True)
    assert "自动申请发送方权限：已关闭" in off_prompt
    assert "自动申请发送方权限：已开启" in on_prompt
    assert "RequestPermission" in on_prompt and "AcceptUserAuthorization" not in on_prompt


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
@pytest.mark.parametrize("seconds", [None, 120], ids=["task", "duration"])
def test_permission_receipt_reports_lifetime_without_predicting_task_end(active, terminal, seconds):
    if seconds is not None:
        active.arguments["expires_in_seconds"] = seconds
    first = conversation.request_permission(active.inv)
    credential = first["credentials"][0]
    assert credential["lifetime"] == ("task" if seconds is None else "duration")
    assert credential["deadline_at"] - credential["issued_at"] == pytest.approx(seconds or 604800)
    assert credential["expires_at"] == (None if seconds is None else credential["deadline_at"])
    if seconds is None:
        assert credential["message_id"] == MESSAGE
    else:
        assert "message_id" not in credential
    replay = conversation.request_permission(active.inv)
    assert replay["credentials"] == first["credentials"]
    assert replay["replayed"] is True
    assert loans(active) == [{**credential, "direction": "received"}]
    active.repository.set_input_state(active.resident, MESSAGE, terminal)
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"]) == (seconds is not None)
    if seconds is None:
        assert loans(active) == []
        with pytest.raises(KeyError):
            permission_system.manage("RevokeTemporaryCredential", {"credential_id": credential["credential_id"]}, actor="lender")
    else:
        assert permission_system.manage("RevokeTemporaryCredential", {"credential_id": credential["credential_id"]}, actor="lender") == {"revoked": credential["credential_id"]}


@pytest.mark.parametrize("active", ["weixin", "telegram"], indirect=True)
def test_channel_input_keeps_the_users_authorization(active):
    result = conversation.request_permission(active.inv)
    assert result["credentials"]
    assert active.calls[0]["issuer"] == "lender"
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])


def test_task_message_with_attachments_requires_no_evidence_and_no_explicit_message_id(active):
    active.job["input_message"]["content_parts"] = [
        {"type": "text", "text": TEXT},
        {"type": "image", "resource_id": "upload_123456789abc"},
        {"type": "context_reference", "context": {"text": "other context"}},
    ]
    save(active)
    result = conversation.request_permission(active.inv)
    assert result["credentials"] and len(loans(active)) == 1
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])
    facts = active.calls[0]
    assert facts["issuer"] == "lender" and facts["resident_id"] == active.resident
    assert facts["message_id"] == MESSAGE
    assert facts["source_digest"] == hashlib.sha256(
        json.dumps([TEXT], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def test_direct_resident_sender_grants_held_rights_and_rejects_deleted_or_unheld(active, monkeypatch):
    from management_portal.society_service import lifecycle
    from management_portal.society_service.resident import domain as resident_domain
    from tests.support.resident_creation_test_support import _new_session_payload

    monkeypatch.setattr(lifecycle, "wake_execution_binding", lambda *args: None)
    sender_rec = resident_domain.register_resident(
        {**_new_session_payload("Direct Sender"), "lineage_id": active.record["lineage_id"],
         "lineage_folder_path": active.record["workspace_path"]},
        "lender",
        lineage_node={},
    )
    sender = sender_rec["resident_id"]
    active.permissions.place(Fact("resident", sender))
    msg_id = "msg_" + "7" * 32
    exec_id = "execution-" + "7" * 24
    msg = {
        "message_id": msg_id,
        "role": "user",
        "author_id": sender,
        "origin": message_origin(sender),
        "content_parts": [{"type": "text", "text": "请协助修改该设计文档"}],
    }
    active.repository.accept_user_message(active.resident, msg)
    job = {
        "execution_id": exec_id,
        "user_message_id": msg_id,
        "actor": sender,
        "input_message": msg,
        "submitted_at": "2026-11-03T00:00:00Z",
    }
    resident_execution_work.write(active.record, job)
    active.agent.begin_execution(
        execution_id=exec_id, agent_id=active.resident, actor_ref=sender, provider="codex",
        started_at="2026-11-03T00:00:00Z",
    )
    execution_inputs.attach(active.agent, exec_id, [{"message_id": msg_id, "role": "primary"}])
    active.repository.set_input_state(active.resident, msg_id, "running")
    inv = SimpleNamespace(
        caller=active.resident,
        context=SimpleNamespace(execution_id=exec_id),
        argument={"credentials": [REQUEST]}.get,
    )

    # Sender Resident does not hold the permission yet -> clear refusal naming sender & resource.
    with pytest.raises(PermissionError, match=f"{sender}.*{REQUEST['resource_id']}.*{REQUEST['a']}"):
        conversation.request_permission(inv)
    assert not active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])

    # Grant the sender Resident -> succeeds and records sender Resident as issuer.
    active.permissions.grant(sender, REQUEST["resource_id"])
    granted = conversation.request_permission(inv)
    assert granted["credentials"][0]["issued_by"] == sender
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])
    with active.permissions.store.read() as connection:
        receipts = active.permissions.store.user_authorizations(connection, active.resident, msg_id)
    assert len(receipts) == 1 and receipts[0]["issuer"] == sender and receipts[0]["evidence"] is None

    # A deleted Resident sender can no longer issue.
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    with active.repository.state_store.database.transaction() as connection:
        get_directory_cleanup_store().lock(connection)
        assert connection.execute("DELETE FROM residents WHERE resident_id=%s", (sender,)).rowcount == 1
    with pytest.raises(PermissionError, match="active Resident sender"):
        conversation.request_permission(inv)


@pytest.mark.parametrize("forgery", [
    "no_origin", "initiated_by_user", "forged_author", "initiated_by_other",
    "missing_actor", "system_role", "wrong_message", "service_sender",
])
def test_source_uses_authenticated_sender_and_accepted_actor(active, forgery):
    item = active.job
    message = item["input_message"]
    if forgery == "no_origin":
        message.pop("origin")
    elif forgery == "initiated_by_user":
        item["actor"] = message["author_id"] = active.resident
        message["origin"] = message_origin(active.resident, initiated_by="lender")
    elif forgery == "forged_author":
        message["author_id"] = "different_user"
    elif forgery == "initiated_by_other":
        message["origin"] = message_origin("lender", initiated_by=active.resident)
    elif forgery == "missing_actor":
        item["actor"] = "another_user"
    elif forgery == "system_role":
        message["role"] = "system"
    elif forgery == "service_sender":
        item["actor"] = message["author_id"] = "portal"
        message["origin"] = message_origin("portal")
    else:
        message["message_id"] = "msg_elsewhere"
    from management_portal.society_service.resident.execution_storage import encode
    with active.repository.state_store.database.transaction() as connection:
        connection.execute(
            "UPDATE resident_execution_work SET preparation_json=%s,progress_json=%s WHERE resident_id=%s",
            (encode({"input_message": message}), encode({"actor": item["actor"], "submitted_at": item["submitted_at"]}), active.resident),
        )
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    assert not active.calls


@pytest.mark.parametrize("condition", [
    "queued", "completed", "failed", "cancelled", "other_resident", "no_execution",
    "old_execution", "stopped", "fork", "no_relation", "execution_ended",
])
def test_only_the_callers_active_business_input_is_eligible(active, condition):
    if condition in {"queued", "completed", "failed", "cancelled"}:
        active.repository.set_input_state(active.resident, MESSAGE, condition)
    elif condition == "other_resident":
        active.inv.caller = "resident_bbbbbbbbbbbb"
    elif condition == "no_execution":
        active.inv.context.execution_id = ""
    elif condition == "old_execution":
        active.inv.context.execution_id = "execution-old"
    elif condition in {"stopped", "fork"}:
        active.job.update(
            {"stop_requested_at": "2026-11-03T00:00:01Z"}
            if condition == "stopped" else {"operation": "context_fork_create"}
        )
        save(active)
    elif condition == "no_relation":
        with active.agent.database.transaction() as connection:
            connection.execute("DELETE FROM execution_inputs WHERE execution_id=%s", (EXECUTION,))
    else:
        active.agent.finish_execution(EXECUTION, status="completed")
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    assert not active.calls


@pytest.mark.parametrize("caller", ["lender", "portal", ""])
def test_only_real_resident_callers_can_request(active, caller):
    active.inv.caller = caller
    with pytest.raises((PermissionError, ValueError)):
        conversation.request_permission(active.inv)
    assert not active.calls


@pytest.mark.parametrize("update", [
    {"credentials": []},
    {"credentials": [REQUEST] * 21},
    {"credentials": [{**REQUEST, "issuer": "lender"}]},
    {"message_id": ""},
])
def test_precise_nonempty_arguments_are_required(active, update):
    active.arguments.update(update)
    with pytest.raises(ValueError):
        conversation.request_permission(active.inv)
    assert not active.calls


def test_group_member_resolves_explicitly_or_automatically_for_single_sender(active):
    member = "msg_" + "b" * 32
    member_msg = {**deepcopy(active.job["input_message"]), "message_id": member}
    active.job["input_message"]["origin"] = mailbox_origin("lender")
    active.job["mailbox_members"] = [{"user_message_id": member, "actor": "lender", "input_message": member_msg}]
    save(active)
    execution_inputs.attach(active.agent, EXECUTION, [{"message_id": member, "role": "member"}])
    active.repository.set_input_state(active.resident, member, "running")

    # Without message_id, a single-sender Mailbox group resolves cleanly.
    conversation.request_permission(active.inv)
    assert active.calls[0]["message_id"] == member
    assert active.calls[0]["bound_input_message_id"] == MESSAGE

    # With multiple distinct senders, omitting message_id refuses ambiguity; passing message_id succeeds.
    active.permissions.users("other_user", category="intern")
    other_member = "msg_" + "e" * 32
    other_msg = {
        "message_id": other_member,
        "role": "user",
        "author_id": "other_user",
        "origin": message_origin("other_user"),
        "content_parts": [{"type": "text", "text": "second"}],
    }
    active.job["mailbox_members"].append({"user_message_id": other_member, "actor": "other_user", "input_message": other_msg})
    save(active)
    execution_inputs.attach(active.agent, EXECUTION, [{"message_id": other_member, "role": "member"}])
    with pytest.raises(PermissionError, match="message_id"):
        conversation.request_permission(active.inv)
    active.arguments["message_id"] = member
    replayed = conversation.request_permission(active.inv)
    assert replayed["replayed"] is True


def test_grant_is_rolled_back_when_permission_owner_fails(active, monkeypatch):
    def fail(connection, **facts):
        active.sign(connection, **facts)
        raise RuntimeError("audit failed")

    monkeypatch.setattr(permission_system, "request_permission", fail)
    with pytest.raises(RuntimeError, match="audit failed"):
        conversation.request_permission(active.inv)
    assert not loans(active)


def test_terminal_commit_before_grant_is_rechecked_after_lifetime_lock(active, monkeypatch):
    reached, continue_grant = Event(), Event()
    original = inline.lock

    def pause_before_lock(connection, message_id):
        if not reached.is_set():
            reached.set()
            assert continue_grant.wait(5)
        original(connection, message_id)

    monkeypatch.setattr(inline, "lock", pause_before_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        grant = pool.submit(conversation.request_permission, active.inv)
        assert reached.wait(5)
        active.repository.set_input_state(active.resident, MESSAGE, "completed")
        continue_grant.set()
        with pytest.raises(PermissionError):
            grant.result(timeout=5)
    assert not active.calls and not loans(active)


def test_grant_then_terminal_commit_cleans_credentials_in_same_lifetime(active, monkeypatch):
    signed, finish_grant, ending = Event(), Event(), Event()

    def slow_sign(connection, **facts):
        result = active.sign(connection, **facts)
        signed.set()
        assert finish_grant.wait(5)
        return result

    monkeypatch.setattr(permission_system, "request_permission", slow_sign)
    original_end = permission_system.end_task_credentials

    def end(connection, *args):
        ending.set()
        return original_end(connection, *args)

    monkeypatch.setattr(permission_system, "end_task_credentials", end)
    with ThreadPoolExecutor(max_workers=2) as pool:
        grant = pool.submit(conversation.request_permission, active.inv)
        assert signed.wait(5)
        terminal = pool.submit(active.repository.set_input_state, active.resident, MESSAGE, "completed")
        assert ending.wait(5)
        assert not terminal.done()
        finish_grant.set()
        assert grant.result(timeout=5)["credentials"]
        terminal.result(timeout=5)
    assert not loans(active)


@pytest.mark.parametrize("delivered", [True, False])
def test_info_requires_consumption_and_binds_live_task_not_completed_source(active, delivered):
    mid = "msg_" + "c" * 32
    message = {**deepcopy(active.job["input_message"]), "message_id": mid}
    execution_inputs.attach(active.agent, EXECUTION, [{"message_id": mid, "role": "info"}])
    if delivered:
        active.repository.commit_user_message(active.resident, {**message, "released_with": MESSAGE})
        active.repository.set_input_state(active.resident, mid, "completed")
    else:
        active.repository.accept_user_message(active.resident, message)
        active.repository.set_input_state(active.resident, mid, "queued")
    active.arguments["message_id"] = mid
    if not delivered:
        with pytest.raises(PermissionError):
            conversation.request_permission(active.inv)
        return
    conversation.request_permission(active.inv)
    assert active.calls[0]["message_id"] == mid
    assert active.calls[0]["bound_input_message_id"] == MESSAGE
    assert {c["message_id"] for c in loans(active)} == {MESSAGE}
    active.repository.set_input_state(active.resident, MESSAGE, "completed")
    assert not loans(active)


def family_chain(active, *, depth=2, original=None):
    """Actual immutable source segments plus the Society accepted-relay ledger."""
    from management_portal.society_service.family.facade import relay_mark
    from tests.support.society_service_test_support import publish_registered_lineage_members

    previous_resident, previous_id = active.resident, MESSAGE
    first_message = deepcopy(active.job["input_message"])
    lineage = active.repository.state_store.lineage_definition(active.record["lineage_id"])
    publish_registered_lineage_members({**lineage, "nodes": [
        {"id": "resident_" + str(i + 3) * 12} for i in range(depth)
    ]})
    for index in range(depth):
        facade = "resident_" + str(index + 3) * 12
        source_id = "msg_" + str(index + 3) * 32
        active.agent.ensure_agent(facade, actor_ref="lender")
        message = deepcopy(first_message)
        if index < depth - 1:
            message["origin"] = message_origin("lender", initiated_by="resident_" + str(index + 4) * 12)
        elif original is not None:
            message.update(deepcopy(original))
        active.agent.display_chat_message(facade, {**message, "message_id": source_id})
        if index == 0:
            active.job["input_message"]["business_ref"] = relay_mark(facade, source_id)
            active.job["input_message"]["origin"] = message_origin("lender", initiated_by=facade)
            accepted = active.repository.stored_message(active.resident, MESSAGE)
            active.agent.display_chat_message(active.resident, accepted)
            active.agent.update_chat_message(active.resident, MESSAGE, {**accepted, "business_ref": relay_mark(facade, source_id)})
        else:
            prior = active.repository.stored_message(previous_resident, previous_id)
            active.agent.update_chat_message(previous_resident, previous_id, {**prior, "business_ref": relay_mark(facade, source_id)})
        with active.repository.state_store.family_relays.transaction(active.record["lineage_id"], facade) as ledger:
            ledger["links"] = {source_id: {"resident_id": previous_resident, "message_id": previous_id,
                                           "relayed_at": "2026-11-03T00:00:00Z"}}
        previous_resident, previous_id = facade, source_id
    save(active)
    return previous_resident, previous_id


@pytest.mark.parametrize("depth", [1, 2, 4])
@pytest.mark.parametrize("reference", ["default", "original", "delivered"])
def test_persisted_family_relay_chain_reaches_exact_original_user(active, depth, reference):
    source_resident, source_id = family_chain(active, depth=depth)
    if reference == "original":
        active.arguments["message_id"] = source_id
    elif reference == "delivered":
        active.arguments["message_id"] = MESSAGE
    conversation.request_permission(active.inv)
    assert active.calls[0]["source_resident_id"] == source_resident
    assert active.calls[0]["message_id"] == source_id
    assert active.calls[0]["issuer"] == "lender"
    assert active.calls[0]["bound_input_message_id"] == MESSAGE


def test_execution_initiator_requires_a_live_unchanged_verified_family_copy(active, monkeypatch):
    """A relay chain authenticates its original user only for the delivered execution."""
    facade, source = family_chain(active, depth=3)
    active.repository.set_input_state(facade, source, "queued")
    # The standalone resource worker has neither a cached conversation nor an execution port.
    monkeypatch.setattr(resident_conversation_stream, "_REPOSITORIES", {})
    monkeypatch.setattr(resident_conversation_stream, "execution_port", None)
    assert work_origin.execution_initiator(active.resident, EXECUTION) == "lender"
    assert work_origin.execution_initiator(active.resident, "stale-execution") == ""
    copy = active.job["input_message"]
    original = copy["content_parts"]
    copy["content_parts"] = [{"type": "text", "text": "different task"}]
    save(active)
    assert work_origin.execution_initiator(active.resident, EXECUTION) == ""
    copy["content_parts"] = original
    save(active)
    active.repository.set_input_state(facade, source, "cancelled")
    assert active.repository.input_state(facade, source)["state"] == "cancelled"
    assert work_origin.execution_initiator(active.resident, EXECUTION) == ""


@pytest.mark.parametrize("sender_kind", ["user", "resident"])
def test_real_family_relay_resolves_original_sender_without_message_id(active, monkeypatch, sender_kind):
    """Real relay_domain.relay_message delivery from Facade to member traces to original User or Resident sender."""
    from management_portal.society_service import lifecycle, relay_domain
    from management_portal.society_service.resident import (
        domain as resident_domain,
        input_queue_domain as resident_input_queue_domain,
    )
    from tests.support.family_test_support import set_role, set_test_members
    from tests.support.resident_creation_test_support import _new_session_payload

    monkeypatch.setattr(lifecycle, "wake_execution_binding", lambda *args: None)
    lineage_id = active.record["lineage_id"]
    workspace_path = active.record["workspace_path"]
    facade_rec = resident_domain.register_resident(
        {**_new_session_payload("Real Relay Facade"), "lineage_id": lineage_id, "lineage_folder_path": workspace_path},
        "lender",
        lineage_node={},
    )
    router_rec = resident_domain.register_resident(
        {**_new_session_payload("Real Relay Router"), "lineage_id": lineage_id, "lineage_folder_path": workspace_path},
        "lender",
        lineage_node={},
    )
    member_rec = resident_domain.register_resident(
        {**_new_session_payload("Real Relay Member"), "lineage_id": lineage_id, "lineage_folder_path": workspace_path},
        "lender",
        lineage_node={},
    )
    facade_id = facade_rec["resident_id"]
    router_id = router_rec["resident_id"]
    member_id = member_rec["resident_id"]
    set_role(facade_id, family_id="fbi_a1b2c3d4e5f6", actor="lender")
    set_role(router_id, family_id="fbi_a1b2c3d4e5f6", role="router", actor="lender")
    set_role(member_id, family_id="fbi_a1b2c3d4e5f6", role="member", actor="lender")
    with active.repository.state_store.database.transaction():
        set_test_members(facade_id, [member_id])

    if sender_kind == "resident":
        sender_rec = resident_domain.register_resident(
            {**_new_session_payload("Sender Resident"), "lineage_id": lineage_id, "lineage_folder_path": workspace_path},
            "lender",
            lineage_node={},
        )
        sender_id = sender_rec["resident_id"]
        active.permissions.place(Fact("resident", sender_id))
        active.permissions.grant(sender_id, REQUEST["resource_id"])
    else:
        sender_id = "lender"

    active.permissions.place(Fact("resident", facade_id), Fact("resident", router_id), Fact("resident", member_id))
    active.permissions.grant(router_id, facade_id, "@contributor")
    active.permissions.grant(router_id, member_id, "@message")
    # Router itself does NOT hold REQUEST["resource_id"] — only the original sender does.
    assert not active.permissions.holds(router_id, REQUEST["a"], REQUEST["resource_id"])
    assert not active.permissions.holds(member_id, REQUEST["a"], REQUEST["resource_id"])

    assert resident_runtime_domain.read_resident_runtime_settings(member_rec)["allow_request_permission"] is True

    orig_msg = resident_input_queue_domain.build_message("user", "请帮忙处理这个设计文档", sender_id)
    active.repository.accept_user_message(facade_id, orig_msg)
    active.repository.set_input_state(facade_id, orig_msg["message_id"], "queued")

    relayed = relay_domain.relay_message(facade_id, orig_msg["message_id"], member_id, router_id)
    delivered_id = relayed["message_id"]
    delivered_msg = active.repository.stored_message(member_id, delivered_id)

    member_exec = "execution-" + "f" * 24
    member_job = {
        "execution_id": member_exec,
        "user_message_id": delivered_id,
        "actor": sender_id,
        "input_message": delivered_msg,
        "submitted_at": "2026-11-03T00:00:00Z",
    }
    resident_execution_work.write(member_rec, member_job)
    active.agent.begin_execution(
        execution_id=member_exec, agent_id=member_id, actor_ref=sender_id, provider="codex",
        started_at="2026-11-03T00:00:00Z",
    )
    execution_inputs.attach(active.agent, member_exec, [{"message_id": delivered_id, "role": "primary"}])
    active.repository.set_input_state(member_id, delivered_id, "running")

    # A selected project Resident still needs a live, owner-initiated input.
    from management_common.execution.association import execution_scope
    from management_portal.resources.device_identity_backend import _scope_permits

    scope = {"scope_owner": "lender", "use_scope": {"mode": "selected", "principals": [member_id]}}
    with execution_scope(member_exec):
        assert _scope_permits(member_id, scope) is (sender_kind == "user")
        assert not _scope_permits(member_id, {**scope, "scope_owner": "unrelated"})
        assert not _scope_permits(member_id, {**scope, "use_scope": {"mode": "personal"}})
    with execution_scope("stale-execution"):
        assert not _scope_permits(member_id, scope)

    inv = SimpleNamespace(
        caller=member_id,
        context=SimpleNamespace(execution_id=member_exec),
        argument={"credentials": [REQUEST]}.get,
    )
    granted = conversation.request_permission(inv)
    assert granted["credentials"][0]["issued_by"] == sender_id
    assert active.calls[-1]["source_resident_id"] == facade_id
    assert active.calls[-1]["message_id"] == orig_msg["message_id"]
    assert active.calls[-1]["bound_input_message_id"] == delivered_id
    assert active.permissions.holds(member_id, REQUEST["a"], REQUEST["resource_id"])


@pytest.mark.parametrize("reference", ["default", "original", "delivered"])
@pytest.mark.parametrize("breakage", ["missing_link", "different_recipient", "different_message", "forged_origin"])
def test_family_mark_alone_or_untrusted_original_is_not_authority(active, breakage, reference):
    original = None
    if breakage == "forged_origin":
        original = {"author_id": active.resident, "origin": message_origin(active.resident, initiated_by="lender")}
    source_resident, source_id = family_chain(active, depth=1, original=original)
    active.repository.set_input_state(source_resident, source_id, "completed")
    if reference == "original":
        active.arguments["message_id"] = source_id
    elif reference == "delivered":
        active.arguments["message_id"] = MESSAGE
    if breakage == "forged_origin":
        assert work_origin.execution_initiator(active.resident, EXECUTION) == ""
        with pytest.raises(PermissionError):
            conversation.request_permission(active.inv)
        assert not active.calls and not loans(active)
        return
    with active.repository.state_store.family_relays.transaction(active.record["lineage_id"], source_resident) as ledger:
        if breakage == "missing_link":
            ledger.clear()
        else:
            ledger["links"][source_id]["resident_id" if breakage == "different_recipient" else "message_id"] = "unrelated"
    assert work_origin.execution_initiator(active.resident, EXECUTION) == ""
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    assert not active.calls


def test_relay_aliases_share_receipt_and_cannot_reissue_after_revocation(active):
    source_resident, source_id = family_chain(active, depth=3)
    first = conversation.request_permission(active.inv)
    for alias in (MESSAGE, "msg_" + "3" * 32, source_id):
        active.arguments["message_id"] = alias
        repeated = conversation.request_permission(active.inv)
        assert repeated["replayed"]
        assert repeated["authorization_id"] == first["authorization_id"]
        assert repeated["credentials"] == first["credentials"]
    assert len(loans(active)) == 1
    assert {facts["message_id"] for facts in active.calls} == {source_id}
    assert {facts["source_resident_id"] for facts in active.calls} == {source_resident}
    permission_system.manage(
        "RevokeTemporaryCredential",
        {"credential_id": first["credentials"][0]["credential_id"]},
        actor="lender",
    )
    active.arguments["message_id"] = "msg_" + "4" * 32
    with pytest.raises(PermissionError, match="已失效"):
        conversation.request_permission(active.inv)
    assert not active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])


@pytest.mark.parametrize("breakage", ["cycle", "too_deep", "missing_mark", "unrelated_message"])
def test_relay_alias_requires_complete_bounded_delivery_chain(active, breakage):
    from management_portal.society_service.family.facade import MAX_RELAY_HOPS, relay_mark

    depth = MAX_RELAY_HOPS + 1 if breakage == "too_deep" else 2
    source_resident, source_id = family_chain(active, depth=depth)
    active.arguments["message_id"] = MESSAGE
    if breakage == "cycle":
        original = active.repository.stored_message(source_resident, source_id)
        active.agent.update_chat_message(
            source_resident, source_id, {**original, "business_ref": relay_mark(active.resident, MESSAGE)},
        )
        with active.repository.state_store.family_relays.transaction(active.record["lineage_id"], active.resident) as ledger:
            ledger["links"] = {MESSAGE: {"resident_id": source_resident, "message_id": source_id}}
    elif breakage == "missing_mark":
        accepted = active.repository.stored_message(active.resident, MESSAGE)
        active.agent.update_chat_message(active.resident, MESSAGE, {**accepted, "business_ref": "ordinary-forward"})
    elif breakage == "unrelated_message":
        active.arguments["message_id"] = "msg_" + "8" * 32
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    assert not active.calls and not loans(active)


def test_explicit_lifetime_is_passed_to_permission_owner_with_proven_source(active):
    active.arguments["expires_in_seconds"] = 3600
    conversation.request_permission(active.inv)
    assert active.calls[0]["expires_in_seconds"] == 3600
    assert active.calls[0]["execution_id"] == EXECUTION
    active.repository.set_input_state(active.resident, MESSAGE, "completed")
    assert active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)


def test_replay_uses_same_receipt_only_while_the_bound_task_is_live(active):
    first = conversation.request_permission(active.inv)
    again = conversation.request_permission(active.inv)
    assert not first["replayed"] and again["replayed"]
    assert first["authorization_id"] == again["authorization_id"]
    assert first["credentials"] == again["credentials"]
    assert len(loans(active)) == 1
    active.repository.set_input_state(active.resident, MESSAGE, "completed")
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    assert not active.permissions.holds(active.resident, REQUEST["a"], REQUEST["resource_id"])


def test_deleted_resident_cannot_use_retained_execution_work(active):
    active.repository.state_store.remove_residents([{
        "resident_id": active.resident, "deleted_at": "2026-11-03T00:02:00Z", "deleted_by": "lender",
    }])
    with pytest.raises(PermissionError, match="live Resident"):
        conversation.request_permission(active.inv)
    assert not active.calls


@pytest.mark.parametrize("delivered", [True, False], ids=["jsonb-True", "jsonb-False"])
def test_append_requires_persisted_provider_delivery(active, delivered):
    from management_portal.execution.appended_input_projection import materialize_delivered_input
    from management_portal.execution.contracts import ExecutionInputControl

    mid = "msg_" + "d" * 32
    active.repository.commit_user_message(active.resident, {**deepcopy(active.job["input_message"]), "message_id": mid})
    if delivered:
        session = active.agent.ensure_provider_session(
            provider="codex", backend_session_id="authorization-test-session",
            backend_route_id="", agent_id=active.resident, actor_ref="lender",
        )
        active.agent.bind_execution_provider_session(EXECUTION, provider_session_ref=session["provider_session_ref"])
        active.agent.record_input_acceptance(EXECUTION, agent_id=active.resident, provider_turn_id="turn-auth")
        source = active.agent.chat_message(active.resident, mid)
        control = ExecutionInputControl.new(
            execution_id=EXECUTION, actor="lender", input=[{"type": "text", "text": TEXT}],
            expected_turn_id="turn-auth", source_segment_id=source["segment_id"],
        )
        materialize_delivered_input(
            active.agent, {**control.to_payload(), "status": "delivered", "updated_at": "2026-11-03T00:01:00Z"},
        )
    active.repository.set_input_state(active.resident, mid, "completed" if delivered else "queued")
    active.arguments["message_id"] = mid
    if not delivered:
        with pytest.raises(PermissionError):
            conversation.request_permission(active.inv)
        return
    conversation.request_permission(active.inv)
    assert active.calls[0]["message_id"] == mid
    assert active.calls[0]["bound_input_message_id"] == MESSAGE


def test_stop_and_request_share_the_current_work_row_fence(active, monkeypatch):
    entered, release, stopping = Event(), Event(), Event()

    def sign(connection, **facts):
        result = active.sign(connection, **facts)
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(permission_system, "request_permission", sign)

    def stop():
        stopping.set()
        return active.repository.state_store.request_resident_execution_stop(
            active.resident, EXECUTION, MESSAGE, "lender", "2026-11-03T00:01:00Z",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        grant = pool.submit(conversation.request_permission, active.inv)
        assert entered.wait(5)
        stopped = pool.submit(stop)
        assert stopping.wait(5)
        assert not stopped.done()
        release.set()
        assert grant.result(timeout=5)["credentials"]
        assert stopped.result(timeout=5)
    with pytest.raises(PermissionError):
        conversation.request_permission(active.inv)
    active.repository.set_input_state(active.resident, MESSAGE, "cancelled")
    assert not loans(active)


def test_plain_text_delivery_no_longer_mints_or_rewrites_authorization(active, monkeypatch):
    message = {
        "message_id": "msg_" + "9" * 32,
        "role": "user",
        "content_parts": [{"type": "text", "text": "我给你临时凭证"}],
    }
    arguments = {"resident_id": active.resident, "message": message}

    def deliver(inv, resident_id, body, **kwargs):
        assert body == message and "lending" not in kwargs
        return {"message_id": body["message_id"]}

    monkeypatch.setattr(conversation, "deliver", deliver)
    inv = SimpleNamespace(argument=arguments.get, caller="lender", idempotency_key="ordinary-delivery")
    assert conversation.deliver_message(inv)["message_id"] == message["message_id"]
    assert not active.calls and not loans(active)
