"""Shared test fixtures for family mailbox projection."""

from tests.support.family_test_support import set_test_members
from copy import deepcopy
from types import SimpleNamespace
import uuid
import pytest
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, record_domain as resident_record_domain
from tests.support.family_test_support import set_role
from management_portal.society_service.resident.execution_storage import queue_input
from tests.support.cross_owner_storage_test_support import ACTOR
from tests.support.team_workflow_test_support import instruction, team  # noqa: F401
from tests.support.resident_mailbox_test_support import _queue


@pytest.fixture
def grouped_family(team):
    return make_grouped_family(team)


def make_grouped_family(team, nested=False):
    facade_id = team.source["resident_id"]
    ids = ["msg_" + uuid.uuid4().hex for _ in range(2)]
    outer = None
    if nested:
        outer = _outer(team, facade_id)
    member_id, (head, first, second, other) = _queue(team, business_refs={
        i: family_facade.relay_mark(facade_id, mid) for i, mid in enumerate(ids, 1)
    })
    set_role(facade_id, family_id="fbi_85089d425601", actor=ACTOR)
    set_role(member_id, family_id="fbi_85089d425601", role="member", actor=ACTOR)
    set_test_members(facade_id, [member_id])
    facade = resident_record_domain.find_resident(facade_id)
    repository = resident_conversation_stream.get_repository()
    requests = []
    for index, member_message in enumerate((first, second)):
        message = {
            "message_id": ids[index], "role": "user", "author_id": ACTOR,
            "content_parts": [{"type": "text", "text": "Family request"}],
            "created_at": "2026-10-26T00:00:00Z",
        }
        if outer:
            message["business_ref"] = family_facade.relay_mark(outer[0], outer[1][index])
        repository.append_message(facade_id, message)
        repository.set_input_state(facade_id, message["message_id"], "queued")
        family_facade.complete_relay((facade_id, message["message_id"]), member_id, member_message)
        requests.append(message)
    merged = instruction(team, "MergeMailboxItems", {
        "resident_id": member_id, "message_ids": [first, second],
    })
    assert merged.status == "committed"
    group_id = merged.result["group_message_id"]
    case = SimpleNamespace(
        team=team, facade=facade, facade_id=facade_id, member_id=member_id,
        originals=(first, second), head=head, group_id=group_id, requests=requests, repository=repository,
    )
    if outer:
        _nest(case, outer)
    return case


def _run_group(case):
    repository = case.repository
    record = resident_record_domain.find_resident(case.member_id)
    work = resident_execution_work.read(record)
    group_work = next(item for item in work["queue"] if item["user_message_id"] == case.group_id)
    group = repository.state_store.mailbox_entry(case.member_id, case.group_id)["message"]
    repository.append_message(case.member_id, group)
    repository.set_input_state(case.member_id, case.head, "completed")
    # Only the remote Worker result is stubbed. The active turn, Mailbox,
    # conversation, group membership and Family relay all use isolated PG.
    execution_id = "mailbox-group-execution"
    case.team.owners.monkeypatch.setattr(case.team.owners.execution, "states", lambda requested: {
        key: {"execution_id": key, "status": "running"} for key in requested
    })
    resident_execution_work.write(record, {
        **queue_input(group_work), "execution_id": execution_id, "submitted_at": "2026-10-26T00:01:00Z",
        "queue": [item for item in work["queue"] if item["user_message_id"] != case.group_id],
    })
    repository.set_input_state(case.member_id, case.group_id, "running")
    repository.set_state(case.member_id, {
        "work_state": "running", "work_phase": "starting_session", "active_message_id": case.group_id,
    })
    reply = {
        "message_id": "msg_" + uuid.uuid4().hex, "role": "agent", "author_id": case.member_id,
        "reply_to_message_id": case.group_id, "created_at": "2026-10-26T00:01:00Z",
        "content_parts": [{"type": "text", "text": "group progress"}],
    }
    repository.append_message(case.member_id, reply)
    return reply


def _messages(case):
    return family_facade.project_messages(
        case.facade, deepcopy(case.requests),
        input_states={message["message_id"]: "completed" for message in case.requests},
    )


def _outer(team, inner_id):
    outer = lineage_resident_nodes.create_lineage_resident(team.lineage_id, {
        "title": "Outer facade", "backend": "codex", "mode": "new_session",
    }, ACTOR)["resident"]
    outer_id = outer["resident_id"]
    set_role(outer_id, family_id="fbi_85089d425602", actor=ACTOR)
    set_role(inner_id, family_id="fbi_85089d425602", role="member", actor=ACTOR)
    set_test_members(outer_id, [inner_id])
    return outer_id, ["msg_" + uuid.uuid4().hex for _ in range(2)]


def _nest(case, outer=None):
    inner_id = case.facade_id
    outer_id, ids = outer or _outer(case.team, inner_id)
    requests = []
    for mid, inner in zip(ids, case.requests):
        message = {**deepcopy(inner), "message_id": mid}
        message.pop("business_ref", None)
        case.repository.append_message(outer_id, message)
        case.repository.set_input_state(outer_id, message["message_id"], "queued")
        family_facade.complete_relay((outer_id, message["message_id"]), inner_id, inner["message_id"])
        requests.append(message)
    case.facade_id = outer_id
    case.facade = resident_record_domain.find_resident(outer_id)
    case.requests = requests
    return inner_id
