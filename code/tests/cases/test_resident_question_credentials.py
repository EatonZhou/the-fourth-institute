"""A question set can ask the user to lend permissions; the answer lends exactly those.

:module: resident.identity
:importance: P1
:design: decision_1e2eb869bc10, decision_b820faf42218
"""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from management_common.async_questions import (
    ANSWER_PART, CREDENTIAL_APPROVE, CREDENTIAL_DECLINE, approved_credentials, decode_question_content,
)
from management_portal.permission_system import activate_approved_task_credentials
from management_portal.permission_system.temporary import LoanRefused
from management_portal.society_service.resident_prepared_input_admission import approval_for
from tests.cases.isa_test_support import run
from tests.cases.test_prepared_family_approval import approval, delivery_resident, future_creation_store  # noqa: F401

RESIDENT = "resident_aaaaaaaaaaaa"
LEND = {"a": "@contributor", "resource_id": "workbench_0123456789ab"}


def fence(*questions):
    return "需要你的确认。\n```portal-question\n" + json.dumps(list(questions), ensure_ascii=False) + "\n```\n"


def questions_of(text):
    parts = decode_question_content([{"type": "text", "text": text}], RESIDENT, "msg_ask")
    return next(part for part in parts if part["type"] == "async_questions")["questions"]


def test_permission_request_has_fixed_options_and_exact_permissions():
    """权限请求问题的选项固定为同意与不交出，并保留去重后的精确权限"""
    questions = questions_of(fence(
        {"title": "交出协作权限来发布吗？", "options": ["随便"], "credentials": [LEND, dict(LEND)]},
        {"title": "范围？", "options": ["定向"]},
    ))
    assert questions[0]["options"] == [CREDENTIAL_APPROVE, CREDENTIAL_DECLINE]
    assert questions[0]["credentials"] == [LEND]
    assert "credentials" not in questions[1] and questions[1]["options"] == ["定向"]


@pytest.mark.parametrize("credentials", [
    [], [{"a": "@contributor"}], [{"a": "@contributor", "resource_id": ""}],
    [{"a": "@contributor", "resource_id": "workbench x"}], [{**LEND, "expires_in_seconds": 60}], "@contributor",
    [LEND] * 21,
])
def test_malformed_permission_request_stays_text(credentials):
    """权限请求格式不精确或超过一条消息可交出的数量时整段保持为文本"""
    parts = [{"type": "text", "text": fence({"title": "交出权限？", "credentials": credentials})}]
    assert decode_question_content(parts, RESIDENT, "msg_ask") == parts


def test_only_approved_requests_lend_their_permissions():
    """只有回答为同意的权限请求问题交出其权限"""
    other = {"a": "UpdateResource", "resource_id": "repo_0123456789ab"}
    questions = questions_of(fence(
        {"title": "交出工作台权限？", "credentials": [LEND]},
        {"title": "交出仓库权限？", "credentials": [other, LEND]},
        {"title": "范围？"},
    ))
    answers = [{"question_index": 0, "answer": CREDENTIAL_DECLINE},
               {"question_index": 1, "answer": " " + CREDENTIAL_APPROVE + " "},
               {"question_index": 2, "answer": CREDENTIAL_APPROVE}]
    assert approved_credentials(questions, answers) == [other, LEND]
    assert approved_credentials(questions, [{"question_index": 0, "answer": CREDENTIAL_DECLINE}]) == []


def test_answer_lends_exactly_what_it_approves(approval):
    """批准内容、实际接收者和暂存凭证必须精确匹配，失败不激活权限。"""
    user, permissions, repo, args, grant, _, _ = approval
    facade = args["resident_id"]
    worker = grant["principal_id"]
    mid = grant["message_id"]
    message = args["message"]
    scope = {"a": grant["a"], "resource_id": grant["resource_id"]}
    approved = approval_for(facade, message)
    assert approved.recipient == worker
    assert approved.credentials == ((scope["a"], scope["resource_id"]),)
    decline = deepcopy(message)
    decline["content_parts"][1]["answers"][0]["answer"] = CREDENTIAL_DECLINE
    assert approval_for(facade, decline) is None
    assert approval_for(facade, {"content_parts": [{"type": "text", "text": "hi"}]}) is None
    with pytest.raises(ValueError, match="问题不存在"):
        approval_for(RESIDENT, message)
    run("PrepareResidentInput", args, actor=user).raise_for_error()
    assert run("DeliverMessage", args, actor=user, key="missing").status != "committed"
    assert repo.message(worker, mid) is None
    assert run("CreateTemporaryCredential", grant, actor=user).raise_for_error()["state"] == "pending"
    for invalid, error in [
        ([], LoanRefused),
        ([scope, {**scope, "a": "@viewer"}], LoanRefused),
        ([scope, scope], ValueError),
    ]:
        with pytest.raises(error), permissions.store.transaction() as connection:
            activate_approved_task_credentials(connection, issuer=user, resident_id=worker,
                                              message_id=mid, credentials=invalid)
        assert not permissions.holds(worker, scope["a"], scope["resource_id"])
    assert run("DeliverMessage", args, actor=user, key="exact").raise_for_error()["accepted"]
    assert permissions.holds(worker, scope["a"], scope["resource_id"])
