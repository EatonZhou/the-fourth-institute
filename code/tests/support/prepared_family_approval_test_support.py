"""Shared test fixtures for prepared family approval."""

from tests.support.family_test_support import set_test_members
import pytest
from management_common.async_questions import CREDENTIAL_APPROVE, question_message_parts
from management_portal.society_service.family.relay_marks import relay_mark
from management_portal import society_service
from management_portal.execution.service import ExecutionService
from management_portal.permission_system.facts import Fact
from management_portal.society_service import contracts, server; from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, domain as resident_domain, input_queue_domain as resident_input_queue_domain, protocol as resident_protocol
from management_portal.society_service.transport import SocietyServiceClient
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.family_test_support import set_role
from tests.support.permission_test_support import enable
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401
from tests.support.resident_creation_test_support import _new_session_payload, future_creation_store  # noqa: F401


@pytest.fixture
def approval(delivery_resident, monkeypatch, request):
    facade_id = delivery_resident["resident_id"]
    lineage_id = delivery_resident["lineage_id"]

    def register(title):
        return resident_domain.register_resident({
            **_new_session_payload(title), "lineage_id": lineage_id,
            "lineage_folder_path": delivery_resident["workspace_path"],
        }, "sample_admin", lineage_node={})["resident_id"]

    worker_id = register("Question worker")
    nested_id = register("Nested facade") if getattr(request, "param", False) else ""
    resident_protocol.change_resident_state(worker_id, "sample_admin", state_domain="intake", transition="close")
    set_role(facade_id, family_id="fbi_family0001", actor="sample_admin")
    set_role(worker_id, family_id="fbi_family0001", role="member", actor="sample_admin")
    with get_lineage_data_store().database.transaction() as connection:
        set_test_members(facade_id, [nested_id or worker_id])
        if nested_id:
            set_test_members(nested_id, [worker_id])
    repo = resident_conversation_stream.get_repository()
    user = "family-approval-user"
    permissions = enable(monkeypatch)
    permissions.users(user)
    permissions.place(Fact("resident", facade_id))
    permissions.place(Fact("resident", worker_id))
    permissions.grant(user, facade_id, "@communicate")
    permissions.grant(user, facade_id, "CancelInput")
    permissions.deny(user, worker_id, "@communicate")
    issuer_grant = permissions.grant(user, "@operations", "@full")

    def dispatch(_client, method, params=None, **kwargs):
        assert method == "domain.call"
        operation = contracts.operation_contract(params["domain"], params["name"])
        handler, bound = server._bind_domain_call(params["domain"], params["name"], params["args"], params["kwargs"])
        return server._invoke_domain(operation, handler, bound)

    client = SocietyServiceClient()
    monkeypatch.setattr(SocietyServiceClient, "_request", dispatch)
    monkeypatch.setattr(society_service, "get_society_service", lambda: client)
    monkeypatch.setattr(ExecutionService, "accounts", lambda _service: {"accounts": []})

    permission = {"a": "@full", "resource_id": "@operations"}
    outer = resident_input_queue_domain.build_message("user", "Check this", user)
    inner = resident_input_queue_domain.build_message("user", "Check this", user)
    middle = None
    if nested_id:
        middle = resident_input_queue_domain.build_message("user", "Check this", user)
        middle["business_ref"] = relay_mark(facade_id, outer["message_id"])
        inner["business_ref"] = relay_mark(nested_id, middle["message_id"])
    else:
        inner["business_ref"] = relay_mark(facade_id, outer["message_id"])
    repo.append_message(facade_id, outer)
    repo.append_message(worker_id, inner)
    repo.set_input_state(facade_id, outer["message_id"], "queued")
    repo.set_input_state(worker_id, inner["message_id"], "running")
    if middle is not None:
        repo.append_message(nested_id, middle)
        repo.set_input_state(nested_id, middle["message_id"], "queued")
        family_facade.complete_relay((nested_id, middle["message_id"]), worker_id, inner["message_id"])
        family_facade.complete_relay((facade_id, outer["message_id"]), nested_id, middle["message_id"])
    else:
        family_facade.complete_relay((facade_id, outer["message_id"]), worker_id, inner["message_id"])
    question = resident_input_queue_domain.build_message("agent", "", worker_id)
    question["reply_to_message_id"] = inner["message_id"]
    question["content_parts"] = question_message_parts("", [{
        "question_index": 0, "title": "May I use the shared authority?", "credentials": [permission],
    }], worker_id, question["message_id"])
    repo.append_message(worker_id, question)
    assert family_facade.relayed_reply(delivery_resident, question["message_id"])["worker_id"] == worker_id
    message_id = question["content_parts"][0]["answer_message_id"]
    args = {"resident_id": facade_id, "message": {"message_id": message_id, "content_parts": [
        {"type": "text", "text": CREDENTIAL_APPROVE}, {
        "type": "async_question_answer", "source_message_id": question["message_id"],
        "answers": [{"question_index": 0, "answer": CREDENTIAL_APPROVE}],
    }]}}
    credential = {"principal_id": worker_id, "message_id": message_id, **permission}
    return user, permissions, repo, args, credential, issuer_grant, nested_id
