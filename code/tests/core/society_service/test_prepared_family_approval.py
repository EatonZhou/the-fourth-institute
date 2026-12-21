"""A projected approval grants only to the worker that asked the question.

:module: platform.core
"""

from tests.support.family_test_support import set_test_members
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401 - fixture dependencies
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401 - fixture dependencies

from tests.support.prepared_family_approval_test_support import approval
from unittest.mock import Mock

import pytest

from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.lineage import message_events as lineage_message_events; from management_portal.society_service.resident import record_domain as resident_record_domain
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.isa_test_support import run




@pytest.mark.parametrize("approval", [False, True], indirect=True, ids=["one-facade", "nested-facades"])
@pytest.mark.parametrize("outward", [False, True], ids=["projected", "outward"])
def test_facade_approval_uses_real_user_and_persisted_worker(approval, outward):
    user, permissions, repo, args, credential, _, nested_id = approval
    facade_id, message_id, worker_id = args["resident_id"], credential["message_id"], credential["principal_id"]
    if outward:
        from management_common.async_questions import question_message_parts
        from management_portal.society_service.resident.input_queue_domain import build_message

        question = build_message("agent", "", facade_id)
        question["recipients"] = [{"kind": "user", "id": user}]
        question["origin"]["initiated_by"] = {"kind": "resident", "id": worker_id}
        question["content_parts"] = question_message_parts("", [{
            "question_index": 0, "title": "Approve the member's request?",
            "credentials": [{"a": credential["a"], "resource_id": credential["resource_id"]}],
        }], facade_id, question["message_id"])
        repo.append_message(facade_id, question)
        message_id = question["content_parts"][0]["answer_message_id"]
        credential["message_id"] = args["message"]["message_id"] = message_id
        args["message"]["content_parts"][1]["source_message_id"] = question["message_id"]
    assert not permissions.holds(user, "@communicate", worker_id)
    receipt = run("PrepareResidentInput", args, actor=user, key="facade-prepare").raise_for_error()
    assert receipt["resident_id"] == facade_id
    assert receipt["credential_recipient_id"] == worker_id
    assert receipt["credential_message_id"] == message_id
    assert repo.message(facade_id, message_id) is None and repo.message(worker_id, message_id) is None
    assert run("DeliverMessage", {**args, "resident_id": worker_id}, actor=user,
               key="send-direct-to-worker").status != "committed"
    assert run("CreateTemporaryCredential", {**credential, "principal_id": facade_id},
               actor=user, key="stage-at-facade").status != "committed"
    assert run("CreateTemporaryCredential", credential, actor=user, key="stage-at-worker").raise_for_error()["state"] == "pending"
    assert not permissions.holds(worker_id, "@full", "@operations")
    assert run("DeliverMessage", args, actor=user, key="send-facade-approval").raise_for_error()["accepted"]
    for target in filter(None, (facade_id, nested_id, worker_id)):
        message = repo.message(target, message_id)
        assert message["author_id"] == user
        assert message["origin"]["sender"] == {"kind": "user", "id": user}
        assert permissions.holds(target, "@full", "@operations") == (target == worker_id)
    assert family_facade.relay_links(resident_record_domain.find_resident(facade_id))[message_id]["resident_id"] == (nested_id or worker_id)
    if nested_id:
        assert family_facade.relay_links(resident_record_domain.find_resident(nested_id))[message_id]["resident_id"] == worker_id
    assert run("DeliverMessage", args, actor=user, key="resend-facade-approval").raise_for_error()["accepted"]
    repo.set_input_state(worker_id, message_id, "completed")
    assert not permissions.holds(worker_id, "@full", "@operations")


@pytest.mark.parametrize("invalid", ["unprepared", "missing", "extra", "revoked", "issuer-revoked", "target-changed", "closed"])
def test_invalid_facade_approval_does_not_admit_or_wake(approval, monkeypatch, invalid):
    user, permissions, repo, args, credential, issuer_grant, _ = approval
    facade_id, message_id, worker_id = args["resident_id"], credential["message_id"], credential["principal_id"]
    if invalid != "unprepared":
        run("PrepareResidentInput", args, actor=user, key="facade-prepare").raise_for_error()
    if invalid not in {"unprepared", "missing"}:
        staged = run("CreateTemporaryCredential", credential, actor=user, key="stage-worker").raise_for_error()
    if invalid == "extra":
        result = run("CreateTemporaryCredential", {**credential, "a": "@read"}, actor=user, key="stage-extra")
        if result.status != "committed":
            assert "批准" in result.error["message"]
            return  # This request was stopped at staging, before delivery was attempted.
    elif invalid == "revoked":
        run("RevokeTemporaryCredential", {"credential_id": staged["credential_id"]}, actor=user,
            key="revoke-staged").raise_for_error()
    elif invalid == "issuer-revoked":
        with permissions.store.transaction() as connection:
            permissions.store.delete(connection, where="entry_id=%s", parameters=(issuer_grant.entry_id,))
    elif invalid == "target-changed":
        with get_lineage_data_store().database.transaction() as connection:
            set_test_members(facade_id, [])
    elif invalid == "closed":
        source_id = args["message"]["content_parts"][1]["source_message_id"]
        repo.close_question_set(worker_id, source_id, actor=user)

    wake = Mock()
    monkeypatch.setattr(lineage_message_events, "wake_watchers", wake)
    assert run("DeliverMessage", args, actor=user, key="send-invalid-approval").status != "committed"
    assert repo.message(facade_id, message_id) is None
    assert repo.message(worker_id, message_id) is None
    assert message_id not in family_facade.relay_links(resident_record_domain.find_resident(facade_id))
    assert not permissions.holds(worker_id, "@full", "@operations")
    wake.assert_not_called()


def test_cancelling_at_facade_ends_unreleased_worker_credentials(approval):
    user, permissions, repo, args, credential, _, _ = approval
    facade_id, message_id, worker_id = args["resident_id"], credential["message_id"], credential["principal_id"]
    run("PrepareResidentInput", args, actor=user, key="facade-prepare").raise_for_error()
    assert run("CreateTemporaryCredential", credential, actor=user, key="worker-stage").raise_for_error()["state"] == "pending"
    cancellation = run("CancelInput", {"resident_id": facade_id, "message_id": message_id}, actor=user,
                       key="cancel-prepared-facade-approval").raise_for_error()
    assert cancellation["input_state"] == {"state": "cancelled", "message_id": message_id}
    assert run("CreateTemporaryCredential", credential, actor=user, key="worker-restage").status != "committed"
    assert run("DeliverMessage", args, actor=user, key="send-cancelled-approval").status != "committed"
    assert not permissions.holds(worker_id, "@full", "@operations")
    assert repo.message(facade_id, message_id) is None and repo.message(worker_id, message_id) is None
