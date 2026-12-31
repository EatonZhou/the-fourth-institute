"""Personal assistant first turn with the installed permission scheme.

:module: lineage.family
:design: decision_328fb2548b8f
"""
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from management_portal import society_service
from management_portal.execution.accounts import backends, registrations, selection
from management_portal.identity import presentation_store
from management_portal.permission_system.access.portal_access_control import (
    PortalCredentialStore,
)
from management_portal.permission_system.access.user_enrollment import UserEnrollment
from management_portal.society_service import personal_assistant
from management_portal.society_service.lineage import domain
from management_portal.society_service.resident import (
    catalog,
    conversation_stream,
    domain_common,
    execution_domain,
    execution_work,
)
from management_portal.web import (
    http_request_body,
    http_responses,
    http_user_enrollment,
    personal_ama,
    web_accounts,
)
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401
from tests.support.isa_test_support import ok, run
from tests.support.permission_test_support import permissions  # noqa: F401


def _turn(owners, monkeypatch, starts, rid, text, *, fail_projection):  # noqa: F811
    """Drive the actual continuation with a local model result and no external I/O."""
    execution_domain.resume_resident_execution(rid)
    assert starts[-1][0] == rid
    record = catalog.get_catalog().get(rid)
    assert record["backend_route_id"] == "ready"
    pending = execution_work.read(record)
    source = pending["user_message_id"]
    reply = "msg_" + uuid4().hex
    submitted = []

    def submit(request):
        submitted.append(request)
        owners.data.begin_execution(
            execution_id=request.execution_id, agent_id=rid, actor_ref=request.actor,
            provider=request.provider, started_at=domain_common.now_iso(),
        )
        return {"execution_id": request.execution_id}

    def wait(execution_id, **kwargs):
        if not fail_projection:
            assert kwargs["on_snapshot"]({"status": "running"})
        at = domain_common.now_iso()
        segment = owners.data.put_segment(
            segment_type="model", content=text, status="completed", finished_at=at,
            created_by_agent_id=rid, created_by_actor_ref=rid, execution_id=execution_id,
            metadata={"kind": "final_answer", "message": {
                "message_id": reply, "role": "agent", "author_id": rid,
                "execution_id": execution_id, "created_at": at,
                "reply_to_message_id": source, "parts": [{"type": "text"}],
            }},
        )
        owners.data.append_agent_segments(rid, [segment], actor_ref=pending["actor"])
        owners.data.finish_execution(execution_id, status="completed", finished_at=at)
        snapshot = {"status": "completed", "result": {"status": "completed", "backend_route_id": "ready"}}
        if fail_projection:
            # A fast turn may first be observed at completion. Execution.wait returns
            # the terminal result even if the observer could not publish its state.
            def unavailable(*args, **options):
                raise RuntimeError("temporary projection error")

            with monkeypatch.context() as fault:
                fault.setattr(execution_work, "publish_conversation_state", unavailable)
                assert kwargs["on_snapshot"](snapshot) is False
        else:
            assert kwargs["on_snapshot"](snapshot)
        return snapshot

    monkeypatch.setattr(owners.execution, "submit", submit)
    monkeypatch.setattr(owners.execution, "wait", wait)
    monkeypatch.setattr(owners.execution, "acknowledge", lambda *args, **kwargs: None)
    execution_domain.run_resident_execution(*starts[-1])
    assert [request.execution_id for request in submitted] == [pending["execution_id"]]
    assert "你好" in submitted[0].prompt
    repo = conversation_stream.get_repository()
    assert repo.input_state(rid, source)["state"] == "completed"
    assert repo.message_business_ref(rid, source) == pending["business_ref"]
    return source, reply


def _join_and_sign_in(access, monkeypatch, tmp_path, username):
    """Enroll a member, issue a real local session and follow its automatic assistant binding."""
    credentials = PortalCredentialStore()
    enrollment = UserEnrollment(access, credentials)
    monkeypatch.setattr(web_accounts, "_PORTAL_ACCESS", access)
    monkeypatch.setattr(web_accounts, "_USER_ENROLLMENT", enrollment)
    monkeypatch.setattr(web_accounts, "_SESSION_SIGNING_KEY_PATH", tmp_path / "session-key")
    monkeypatch.setattr(web_accounts, "_SESSION_AUTHORITY", None)
    monkeypatch.setattr(presentation_store, "_STORE", None)
    monkeypatch.setattr(personal_ama, "_session_active", set())
    monkeypatch.setattr(personal_ama, "_session_next_attempt", {})
    monkeypatch.setattr(society_service, "get_society_service", lambda: SimpleNamespace(lineage=domain))
    workers = []
    provision = personal_ama.provision_session

    def track_setup(user, **kwargs):
        worker = provision(user, **kwargs)
        if worker is not None:
            workers.append(worker)
        return worker

    monkeypatch.setattr(personal_ama, "provision_session", track_setup)
    secret = uuid4().hex
    enrollment.create_invitation("test-actor", username, hashlib.sha256(secret.encode()).hexdigest())
    payload = {"invitation_secret": secret, "password": "Local-member-123!", "wait_for_personal_ama": False}
    request = SimpleNamespace(headers={"Content-Type": "application/json"})
    monkeypatch.setattr(http_request_body, "_read_bounded_json_object", lambda *a, **k: payload)
    monkeypatch.setattr(http_responses, "_serve_json", lambda req, code, result: (code, result))
    try:
        status, result = http_user_enrollment.accept_invitation(request, None, "")
        assert status == 201 and result["username"] == username and "personal_ama" not in result
        assert credentials.verify(username, payload["password"])
        session = web_accounts._issue_session_token(username)
        assert web_accounts._verify_session_token(session) == username
    finally:
        for worker in workers:
            worker.join(timeout=20)
            assert not worker.is_alive()
    assert workers
    store = presentation_store.get_portal_ui_state_store()
    ama = store.get(username, personal_ama.NAMESPACE, "primary")["value"]
    assistant = store.get(username, personal_assistant.NAMESPACE, "primary")["value"]
    return ama["resident_id"], assistant


@pytest.mark.parametrize("ready_at_start", [True, False])
def test_personal_first_turn(owners, permissions, monkeypatch, tmp_path, ready_at_start):  # noqa: F811
    """普通用户的首条消息在账号可用后经私人 Router 转交 AMA，回信归到原请求。"""
    user = "newcomer"
    permissions.users("neighbour")
    accounts = []
    monkeypatch.setattr(selection, "observations", lambda: accounts)
    monkeypatch.setattr(owners.execution, "accounts", lambda: {"accounts": accounts})
    starts = []
    monkeypatch.setattr(execution_domain, "start_resident_continuation",
                        lambda record, cid: starts.append((record["resident_id"], cid)))

    def grant_subscription():
        row = registrations.create_registration({
            "account_id": "ready", "provider": "codex", "kind": "subscription_login",
            "route_id": "ready", "config": {"account_dir": str(tmp_path / "ready")},
        }, "portal")
        backends.account_registered(row, "portal", [user])
        accounts.append({"account_id": "ready", "provider": "codex", "kind": "subscription_login",
                         "backend_route_id": "ready", "login_state": "logged_in", "quota_reserve": {"used_up": False}})

    if ready_at_start:
        grant_subscription()
    ama, assistant = _join_and_sign_in(owners.access, monkeypatch, tmp_path, user)
    assert owners.access.user(user)["category"] == "member"
    facade, lineage = assistant["resident_id"], assistant["lineage_id"]
    blocks = ok("GetLineage", {"lineage_id": lineage}, actor=user)["lineage"]["function_blocks"]
    family = next(b["family"] for b in blocks if b.get("family", {}).get("facade") == facade)
    router = family["router"]
    parts = [{"type": "text", "text": "你好"}]
    mid = ok("DeliverMessage", {"resident_id": facade, "message": {"content_parts": parts}}, actor=user)["message_id"]
    result = domain.dispatch_message_arrival(lineage, facade, mid)
    assert [r["status"] for e in result["events"] for r in e["results"]] == ["executed"]
    job = execution_work.read(catalog.get_catalog().get(router))
    assert job["business_ref"] == f"family-route/{facade}/message/{mid}"
    repo = conversation_stream.get_repository()
    if not ready_at_start:
        execution_domain.resume_resident_execution(router)
        assert not starts
        assert repo.input_state(facade, mid)["state"] == "queued"
        grant_subscription()

    packet = {"key": "route", "message": {"text": "自由对话", "data": {"target": ama, "confidence": 99, "scope": "in"}}}
    source, _ = _turn(owners, monkeypatch, starts, router, "<packet>" + json.dumps(packet) + "</packet>",
                      fail_projection=not ready_at_start)
    assert source == job["user_message_id"]
    domain.handle_resident_message_terminal(router, facade, source, lineage_id=lineage)
    source, reply = _turn(owners, monkeypatch, starts, ama, "欢迎！", fail_projection=not ready_at_start)
    received = repo.message(ama, source)
    assert received["author_id"] == user and received["content_parts"] == parts
    messages = ok("GetConversation", {"resident_id": facade}, actor=user)["messages"]
    assert [m["message_id"] for m in messages] == [mid, reply]
    assert messages[-1]["reply_to_message_id"] == mid
    assert messages[-1]["content_parts"][0]["text"] == "欢迎！"
    assert run("GetConversation", {"resident_id": facade}, actor="neighbour").error
