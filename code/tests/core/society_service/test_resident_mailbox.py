"""Mailbox merge and split (decision_15f7df737ed5).

:module: resident.session
"""

from __future__ import annotations

from tests.support.resident_mailbox_test_support import _queue, _waiting
import json
import subprocess
import uuid
from pathlib import Path
import pytest

from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, mailbox as resident_mailbox, record_domain as resident_record_domain, execution_domain as resident_execution_domain, input_queue_domain as resident_input_queue_domain, queue_control_domain as resident_queue_control_domain
from management_portal.society_service.resident import protocol as resident_protocol
from management_portal.society_service.resident import conversation_records as resident_conversation_records
from management_portal.resources.portal import portal_route_script
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401 - fixture
from tests.support.team_workflow_test_support import instruction, team  # noqa: F401 - fixture

LOCAL_POPEN = subprocess.Popen






@pytest.mark.parametrize("source", ["events", "history"])
def test_delivered_mailbox_group_has_original_bodies_before_snapshot_refresh(team, source, monkeypatch):
    """合并消息的实时追加、更新及历史分页均展开原文、作者和时间，无需刷新完整对话。"""
    resident_id, (head, a, b, _other) = _queue(team)
    repository = resident_conversation_stream.get_repository()
    originals = [repository.message(resident_id, member_id) for member_id in (a, b)]
    expected = [{key: member[key] for key in (
        "message_id", "author_id", "origin", "created_at", "content_parts",
    ) if key in member} for member in originals]
    merged = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]})
    assert merged.status == "committed"
    group_id = merged.result["group_message_id"]
    before = resident_protocol.get_resident_conversation_snapshot(resident_id, ACTOR)
    group = repository.state_store.mailbox_entry(resident_id, group_id)["message"]
    repository.append_message(resident_id, group)
    repository.set_input_state(resident_id, group_id, "running")

    if source == "events":
        repository.update_message(resident_id, group_id, message={**group, "name": "Mailbox"})
        events = repository.events_after(resident_id, before["cursor"])["events"]
        delivered = [event["payload"]["message"] for event in events
                     if event["event_type"] in {
                         resident_conversation_records.MESSAGE_APPENDED, resident_conversation_records.MESSAGE_UPDATED,
                     } and event.get("payload", {}).get("message", {}).get("message_id") == group_id]
        assert len(delivered) == 2  # appended and updated must both keep the body
    else:
        tail = resident_input_queue_domain.build_message("agent", "后续回复", resident_id)
        repository.append_message(resident_id, tail)
        latest = resident_protocol.get_resident_conversation_snapshot(resident_id, ACTOR, history_limit=1)
        page = resident_protocol.get_conversation_messages(resident_id, ACTOR, latest["next_page_token"])
        delivered = [message for message in page["messages"] if message["message_id"] == group_id]
        assert len(delivered) == 1

    for message in delivered:
        assert message.get("expanded_members") == expected
        assert message["content_parts"] == group["content_parts"]
    refreshed = resident_protocol.get_resident_conversation_snapshot(resident_id, ACTOR)
    assert next(message for message in refreshed["messages"] if message["message_id"] == group_id)["expanded_members"] == expected
    # Expansion is a read projection; the stored group only references its source members.
    assert "expanded_members" not in repository.message(resident_id, group_id)
    assert [message["message_id"] for message in refreshed["messages"]].count(a) == 0
    assert [message["message_id"] for message in refreshed["messages"]].count(b) == 0
    plain = repository.message(resident_id, head)
    command = ["node", str(Path(__file__).resolve().parents[1] / "javascript/chat_mailbox_delivery.cjs")]

    def local_dom_only(args, *positional, **kwargs):
        assert args == command, "Only the local Chat DOM fixture may run a subprocess"
        return LOCAL_POPEN(args, *positional, **kwargs)

    with monkeypatch.context() as browser:
        browser.setattr(subprocess, "Popen", local_dom_only)
        result = subprocess.run(
            command,
            input=json.dumps({"routeScript": portal_route_script().decode(), "delivered": delivered,
                              "plain": plain, "expected": expected}),
            capture_output=True, text=True, timeout=30,
        )
    assert result.returncode == 0, result.stdout + result.stderr


def test_quiescing_cancels_waiting_group_members(team):
    """取消当前执行且不继续队列时，等待中的群体消息及其成员全部取消"""
    resident_id, (head, a, b, c) = _queue(team)
    merged = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]})
    group_id = merged.result["group_message_id"]
    resident_execution_domain.cancel_resident_execution_for_target(resident_id, ACTOR, head, continue_queue=False)
    repository = resident_conversation_stream.get_repository()
    for message_id in (group_id, a, b, c):
        assert repository.input_state(resident_id, message_id)["state"] == "cancelled"
    assert _waiting(resident_id) == []


def test_withdraw_rolls_back_terminal_states_if_queue_write_fails(team, monkeypatch):
    """撤回群体消息时队列写入失败，群体和成员的状态回滚为 queued"""
    resident_id, (_head, a, b, _c) = _queue(team)
    merged = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]})
    group_id = merged.result["group_message_id"]
    monkeypatch.setattr(resident_execution_work, "write", lambda *_: (_ for _ in ()).throw(RuntimeError("write failed")))
    with pytest.raises(RuntimeError, match="write failed"):
        resident_queue_control_domain._cancel_resident_queue_item(resident_id, ACTOR, group_id)
    repository = resident_conversation_stream.get_repository()
    for message_id in (group_id, a, b):
        assert repository.input_state(resident_id, message_id)["state"] == "queued"
    assert _waiting(resident_id)[0]["user_message_id"] == group_id


@pytest.mark.parametrize('delivered', [False, True])
def test_batch_group_members_keep_waiting_and_consumed_sources_isolated(team, delivered, monkeypatch):
    from management_portal.society_service.resident import mailbox as resident_mailbox
    resident_id, (head, a, b, _) = _queue(team)
    merged = instruction(team, 'MergeMailboxItems', {'resident_id': resident_id, 'message_ids': [a, b]})
    assert merged.status == 'committed'
    group = merged.result['group_message_id']
    repo = resident_conversation_stream.get_repository()
    if delivered:
        repo.append_message(resident_id, repo.state_store.mailbox_entry(resident_id, group)['message'])
    group_message = repo.message(resident_id, group)
    with monkeypatch.context() as patch:
        batches = []
        selected = repo.messages.stored_messages_many

        def read_batch(keys):
            batches.append(keys)
            return selected(keys)

        patch.setattr(repo.messages, "stored_messages_many", read_batch)
        patch.setattr(repo, "message", lambda *_: pytest.fail("one lookup per group member"))
        shown = resident_mailbox.project_messages(resident_id, [group_message], repository=repo)
        assert [row["message_id"] for row in shown[0]["expanded_members"]] == [a, b]
        assert batches == [[(resident_id, a), (resident_id, b)]]
    missing = ('resident_eeeeeeeeeeee', group)
    assert resident_mailbox.members_of_many([(resident_id, group), (resident_id, head), missing]) == {
        (resident_id, group): [a, b], (resident_id, head): [], missing: []}
    parents = [(resident_id, group), (resident_id, head), missing]
    cached = dict.fromkeys(parents)
    cached.update(repo.messages.stored_messages_many(parents))
    with monkeypatch.context() as patch:
        def unexpected_parent_read(*args, **kwargs):
            pytest.fail("group lookup reloaded a parent already in the reply snapshot")

        patch.setattr(repo.messages, "stored_messages_many", unexpected_parent_read)
        assert resident_mailbox.members_of_many(parents, stored_messages=cached) == {
            (resident_id, group): [a, b], (resident_id, head): [], missing: []}

    stored = repo.messages.stored_messages_many([(resident_id, a), (missing[0], a)])
    assert (resident_id, a) in stored and (missing[0], a) not in stored
    if delivered:
        consumed = repo.agent_data.group_source_messages_many([(resident_id, a), (missing[0], a)])
        assert (resident_id, a) in consumed and (missing[0], a) not in consumed
    else:
        instruction(team, 'SplitMailboxItem', {'resident_id': resident_id, 'message_id': group}).raise_for_error()
        assert resident_mailbox.members_of_many([(resident_id, group)]) == {(resident_id, group): []}


def test_merge_puts_one_group_where_the_first_member_waited_and_split_restores_the_members(team):
    """合并后群体放在最早成员的位置，拆分后成员原样回到队列

    MergeMailboxItems 生成署名为 Mailbox 的群体消息；SplitMailboxItem 把原消息按顺序放回，群体以 mailbox_split 结束。

    :design: decision_15f7df737ed5, decision_2a3ff353165c
    """
    resident_id, (head, a, x, b) = _queue(team)

    merged = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [b, a]})

    assert merged.status == "committed"
    group_id = merged.result["group_message_id"]
    assert merged.result["member_message_ids"] == [a, b]
    waiting = _waiting(resident_id)
    assert [item["user_message_id"] for item in waiting] == [group_id, x]
    assert [member["user_message_id"] for member in waiting[0]["mailbox_members"]] == [a, b]
    assert "第 1 条" in waiting[0]["message"] and "第 3 条" in waiting[0]["message"]
    repository = resident_conversation_stream.get_repository()
    group = repository.message(resident_id, group_id)
    assert group["author_id"] == "mailbox"
    assert group["origin"]["schema"] == "tfi.message-origin"
    assert group["origin"]["initiated_by"]["id"] == ACTOR
    assert group["content_parts"][0]["members"] == [{"message_id": a}, {"message_id": b}]
    queue = instruction(team, "GetConversation", {"resident_id": resident_id}).result["queue"]["items"]
    assert [item["message_id"] for item in queue] == [group_id, x]
    summary = queue[0]["content_preview"]
    assert summary.startswith("Mailbox · 2 条消息\n")
    assert f"第 1 条：{a}" in summary and f"第 3 条：{b}" in summary
    assert queue[0]["content_parts"] == [{"type": "text", "text": summary}]
    member_state = instruction(team, "GetInputState", {"resident_id": resident_id, "message_id": a}).result["input_state"]
    assert member_state["state"] == "queued" and member_state["grouped_into_message_id"] == group_id
    record = resident_record_domain.find_resident(resident_id)
    assert resident_execution_work.read(record)["user_message_id"] == head

    split = instruction(team, "SplitMailboxItem", {"resident_id": resident_id, "message_id": group_id})

    assert split.status == "committed"
    assert [item["user_message_id"] for item in _waiting(resident_id)] == [a, b, x]
    ended = repository.input_state(resident_id, group_id)
    assert ended["state"] == "cancelled" and ended["error"]["code"] == "mailbox_split"
    assert "grouped_into_message_id" not in instruction(
        team, "GetInputState", {"resident_id": resident_id, "message_id": a},
    ).result["input_state"]


def test_closed_idle_mailbox_reads_and_merges_waiting_groups(team, monkeypatch):
    """停止接单的空闲 Resident 可以合并排队消息，成员顺序、来源和接单状态保留。"""
    from management_portal.society_service.resident import input_scope

    resident_id, (head, a, b, c, scoped) = _queue(team, 5)
    record = resident_record_domain.find_resident(resident_id)
    record["intake_open"] = False
    resident_record_domain.save_resident_record(record, commit_intake=True)
    repository = resident_conversation_stream.get_repository()
    repository.set_input_state(resident_id, head, "completed")
    resident_execution_work.write(record, {"queue": _waiting(resident_id)})
    input_scope.register(resident_id=resident_id, message_id=scoped, actor=ACTOR, profile={})

    def merge(ids):
        return instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": ids})

    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            from management_common.postgres.admission import read_capacity_error
            raise read_capacity_error()

        patch.setattr(resident_protocol, "_conversation_controls", unavailable)
        receipt = merge([b, a]).raise_for_error()
    group = receipt["group_message_id"]
    denied = merge([group, c, scoped])
    assert denied.error["code"] == "instruction.conflict"

    batches = []
    read_many = repository.messages.stored_messages_many

    def batch(requests):
        batches.append(list(requests))
        return read_many(requests)

    with monkeypatch.context() as patch:
        patch.setattr(repository.messages, "stored_messages_many", batch)
        view = instruction(team, "GetMailbox", {"resident_id": resident_id}).raise_for_error()
    assert [(item["kind"], item["message_id"]) for item in view["pending"]] == [
        ("group", group), ("request", c), ("request", scoped),
    ]
    assert [item["message_id"] for item in receipt["items"]] == [group, c, scoped]
    assert receipt["revision"] == view["revision"]
    # The completed head is read with the waiting items, not in a separate RPC.
    assert batches == [[(resident_id, mid) for mid in [group, c, scoped, head]]]
    members = view["pending"][0]["members"]
    assert [(item["message_id"], item["author_id"]) for item in members] == [(a, ACTOR), (b, ACTOR)]
    assert all(item["preview"] and item["created_at"] for item in members)

    assert merge([c, group]).raise_for_error()["member_message_ids"] == [a, b, c]
    record = resident_record_domain.find_resident(resident_id)
    assert resident_record_domain.resident_intake_state(record) == "closed"
    assert not resident_execution_work.is_active(resident_execution_work.read(record))


def test_large_groups_merge_regroup_and_split_without_losing_members(team):
    """上百条消息合并、再合并和拆分后成员不丢失，队列恢复原状

    :module: resident.identity"""
    resident_id, (head, before, *tail) = _queue(team, 104)
    members, after = tail[:-1], tail[-1]
    original = _waiting(resident_id)

    merged = instruction(team, "MergeMailboxItems", {
        "resident_id": resident_id, "message_ids": list(reversed(members[:51])),
    })
    assert merged.status == "committed"
    first_group = merged.result["group_message_id"]
    assert merged.result["member_message_ids"] == members[:51]
    assert [item["user_message_id"] for item in _waiting(resident_id)] == [
        before, first_group, *members[51:], after,
    ]

    regrouped = instruction(team, "MergeMailboxItems", {
        "resident_id": resident_id, "message_ids": [*reversed(members[51:]), first_group],
    })
    assert regrouped.status == "committed"
    group_id = regrouped.result["group_message_id"]
    assert regrouped.result["member_message_ids"] == members
    waiting = _waiting(resident_id)
    assert [item["user_message_id"] for item in waiting] == [before, group_id, after]
    group = waiting[1]
    assert group["mailbox_members"] == original[1:-1]
    assert all(member_id in group["message"] for member_id in members)
    repository = resident_conversation_stream.get_repository()
    assert repository.message(resident_id, group_id)["content_parts"][0]["members"] == [
        {"message_id": member_id} for member_id in members
    ]
    assert repository.input_state(resident_id, first_group)["state"] == "cancelled"
    assert resident_execution_work.read(resident_record_domain.find_resident(resident_id))["user_message_id"] == head

    split = instruction(team, "SplitMailboxItem", {"resident_id": resident_id, "message_id": group_id})
    assert split.status == "committed"
    assert split.result["member_message_ids"] == members
    assert _waiting(resident_id) == original
    assert repository.input_state(resident_id, group_id)["state"] == "cancelled"
    for member_id in members:
        state = repository.input_state(resident_id, member_id)
        assert state["state"] == "queued"
        assert not state.get("grouped_into_message_id")


def test_merging_a_group_keeps_one_level_and_the_finished_group_finishes_its_members(team):
    """群体再合并仍是一层，群体完成后成员一起完成

    选中已有群体时按成员展开再合并；群体完成后每个成员得到同样的终态和回复。

    :design: decision_15f7df737ed5
    """
    resident_id, (_head, a, b, c) = _queue(team)
    first = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]}).result

    second = instruction(team, "MergeMailboxItems", {
        "resident_id": resident_id, "message_ids": [first["group_message_id"], c],
    }).result

    group_id = second["group_message_id"]
    assert second["member_message_ids"] == [a, b, c]
    repository = resident_conversation_stream.get_repository()
    assert repository.input_state(resident_id, first["group_message_id"])["state"] == "cancelled"
    # The group is delivered with its members; its reply answers them all.
    repository.append_message(resident_id, repository.state_store.mailbox_entry(resident_id, group_id)["message"])
    reply = resident_input_queue_domain.build_message(
        "agent", "一起处理完了", "", message_id="msg_" + uuid.uuid4().hex, reply_to_message_id=group_id,
    )
    resident_lifecycle_domain.append_conversation_message(resident_id, reply)
    repository.set_input_state(resident_id, group_id, "completed")

    record = resident_record_domain.find_resident(resident_id)
    for member in (a, b, c):
        state = repository.input_state(resident_id, member)
        assert state["state"] == "completed" and state["reply_message_ids"] == [reply["message_id"]]


def test_messages_from_different_senders_merge_and_run_as_the_organizer(team):
    """不同发送者的消息可以合并，群体按整理者执行

    群体输入逐条写明发送者并提示由 Resident 自行判断；多发送者的群体以整理者身份执行，单一发送者保持原身份。

    :design: decision_15f7df737ed5
    """
    other = "resident_eeeeeeeeeeee"
    resident_id, (_head, a, b, c) = _queue(team, actors=[ACTOR, ACTOR, other, ACTOR])

    merged = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]})

    assert merged.status == "committed"
    group = _waiting(resident_id)[0]
    assert [member["actor"] for member in group["mailbox_members"]] == [ACTOR, other]
    # Each member keeps its sender in the input; the Resident judges each request by it.
    assert "来自不同发送者" in group["message"] and f"· {other} ·" in group["message"]
    assert group["actor"] == ACTOR
    regrouped = instruction(team, "MergeMailboxItems", {
        "resident_id": resident_id, "message_ids": [c, merged.result["group_message_id"]],
    })
    assert regrouped.status == "committed" and regrouped.result["member_message_ids"] == [a, b, c]


def test_single_unknown_or_non_group_items_are_not_organized(team):
    """单条、未知或非群体消息不能合并或拆分

    合并少于两条、包含不在队列中的消息，或拆分普通消息时返回冲突，队列不变。

    :design: decision_15f7df737ed5, decision_2a3ff353165c
    """
    resident_id, (_head, a, b, _c) = _queue(team)

    single = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a]})
    gone = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, "msg_" + "0" * 32]})
    not_group = instruction(team, "SplitMailboxItem", {"resident_id": resident_id, "message_id": a})

    assert single.error["code"] == "instruction.conflict"
    assert gone.error["code"] == "instruction.conflict"
    assert not_group.error["code"] == "instruction.conflict"
    assert [item["user_message_id"] for item in _waiting(resident_id)] == [a, b, _c]


def test_cancelling_a_group_cancels_its_members_and_its_terminal_fact_finishes_them(team):
    """取消群体消息会取消全部成员，群体终态带给成员

    取消等待中的群体时成员一起取消；群体执行结束的终态事实把同样的终态写给每个成员。

    :design: decision_15f7df737ed5
    """

    resident_id, (_head, a, b, c, d) = _queue(team, 5)
    repository = resident_conversation_stream.get_repository()
    cancelled_group = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [a, b]}).result
    instruction(team, "CancelInput", {"resident_id": resident_id, "message_id": cancelled_group["group_message_id"]})
    assert [repository.input_state(resident_id, member)["state"] for member in (a, b)] == ["cancelled", "cancelled"]

    finished_group = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [c, d]}).result
    group_id = finished_group["group_message_id"]
    repository.set_input_state(resident_id, group_id, "failed", error={"message": "provider error"})
    assert [repository.input_state(resident_id, member)["state"] for member in (c, d)] == ["failed", "failed"]


def test_cancel_input_ends_an_input_nothing_holds_and_leaves_held_ones(team):
    """队列丢下的请求和没有任何工作在处理的 running 输入可以用 CancelInput 结束

    回执停在 queued 或 running、却不在队列里、不是当前工作、也没有未结束的 Execution 的输入永远不会结束；
    CancelInput 把它标为 cancelled 并移出 Mailbox。队列里仍在等待的请求照常撤回。
    """
    from management_portal.society_service.state_store import get_lineage_data_store

    resident_id, (_head, waiting) = _queue(team, 2)
    repository = resident_conversation_stream.get_repository()
    dropped = "msg_" + uuid.uuid4().hex
    resident_lifecycle_domain.accept_resident_user_message(
        resident_id, resident_input_queue_domain.build_message("user", "队列丢下的请求", ACTOR, message_id=dropped))
    repository.set_input_state(resident_id, dropped, "queued")
    stalled = "msg_" + uuid.uuid4().hex
    repository.set_input_state(resident_id, stalled, "running")
    assert get_lineage_data_store().mailbox_entry(resident_id, dropped)["place"] == "pending"

    for message_id in (dropped, stalled):
        result = instruction(team, "CancelInput", {"resident_id": resident_id, "message_id": message_id})
        assert result.result, result.error
        assert result.result["input_state"]["state"] == "cancelled"
        assert repository.input_state(resident_id, message_id)["error"]["code"] == "lost_input"
    assert get_lineage_data_store().mailbox_entry(resident_id, dropped) is None

    instruction(team, "CancelInput", {"resident_id": resident_id, "message_id": waiting})
    assert repository.input_state(resident_id, waiting)["error"]["code"] == "queue_withdrawn"
    assert _waiting(resident_id) == []


def test_missing_waiting_positions_do_not_orphan_group_members(team):
    """A displaced group must still be recoverable after CancelInput on a member."""
    rid, (head, a, b) = _queue(team, 3)
    repo = resident_conversation_stream.get_repository()
    merged = instruction(team, "MergeMailboxItems", {"resident_id": rid, "message_ids": [a, b]})
    group = merged.raise_for_error()["group_message_id"]
    # A pre-fix queue rewrite kept the envelopes and group ownership only.
    repo.state_store.database.write(lambda c: c.execute(
        "UPDATE resident_mailbox SET place='pending' WHERE resident_id=%s AND message_id=ANY(%s)",
        (rid, [group, a, b])))
    assert not _waiting(rid)
    attempted = instruction(team, "CancelInput", {"resident_id": rid, "message_id": a})
    assert attempted.status != "committed"
    assert all(repo.input_status(rid, mid)["state"] == "queued" for mid in [a, b, group])
    restored = instruction(team, "RequeueMessage", {"resident_id": rid, "message_id": group})
    assert restored.status == "committed", restored.error
    job = resident_execution_work.read(resident_record_domain.find_resident(rid))
    assert job["user_message_id"] == head
    assert [item["user_message_id"] for item in job["queue"]] == [group]
    assert [item["user_message_id"] for item in job["queue"][0]["mailbox_members"]] == [a, b]


def test_restored_append_control_is_not_a_lost_or_requeueable_input(team):
    rid, (head,) = _queue(team, 1)
    repo = resident_conversation_stream.get_repository()
    record = resident_record_domain.find_resident(rid)
    mid = "msg_" + uuid.uuid4().hex
    repo.set_input_state(rid, mid, "queued")
    job = resident_execution_work.read(record)
    job["pending_active_turn_inputs"] = [
        {"message_id": mid, "control_id": "resident-input:" + mid, "actor": ACTOR,
         "input": [{"type": "text", "text": "待确认追加"}]},
    ]
    resident_execution_work.write(record, job)
    for command in ("CancelInput", "RequeueMessage"):
        assert instruction(team, command, {"resident_id": rid, "message_id": mid}).status != "committed"
    assert repo.input_status(rid, mid)["state"] == "queued"
    current = resident_execution_work.read(record)
    assert current["user_message_id"] == head
    assert current["pending_active_turn_inputs"] == job["pending_active_turn_inputs"]


def test_cancel_input_leaves_a_finished_run_to_its_own_outcome(team, monkeypatch):
    """CancelInput 不把已有 Execution 的输入记成丢失

    运行结束后，结果要在状态锁释放后才写进输入状态；这期间输入已经不在当前工作里，看起来没有任何工作在处理。
    这时 CancelInput 不把它记成 lost_input，输入状态随后按这次运行的结果结束。
    """
    from tests.support.society_service_test_support import completed_execution

    resident_id, _ = _queue(team, 1)
    repository = resident_conversation_stream.get_repository()
    finished = "msg_" + uuid.uuid4().hex
    repository.set_input_state(resident_id, finished, "running")
    completed_execution(resident_id, finished)

    def unexpected(*args, **kwargs):
        pytest.fail("ownership check under the state lock must not load a full execution")

    from management_portal.society_service.execution_client import agent_data
    monkeypatch.setattr(agent_data, "latest_input_execution", unexpected)
    instruction(team, "CancelInput", {"resident_id": resident_id, "message_id": finished})
    assert repository.input_state(resident_id, finished)["state"] == "running"

    repository.set_input_state(resident_id, finished, "completed")
    assert repository.input_state(resident_id, finished)["state"] == "completed"


def test_merge_all_expands_preview_under_lock_and_rejects_stale_selection(team, monkeypatch):
    resident_id, (head, a, b, c, d, e) = _queue(team, 6)
    initial = instruction(team, "MergeMailboxItems", {"resident_id": resident_id, "message_ids": [b, c]})
    group = initial.raise_for_error()["group_message_id"]

    def merge(ids):
        return instruction(team, "MergeMailboxItems", {
            "resident_id": resident_id, "message_ids": ids, "all_waiting": True,
        })

    def unexpected(*args, **kwargs):
        pytest.fail("merge should not project the whole mailbox")

    monkeypatch.setattr(resident_protocol, "get_resident_mailbox", unexpected)
    for ids in ([], [group], [a, a], [a, b], [head, e]):
        assert merge(ids).error["code"] == "instruction.conflict"
        assert [entry["user_message_id"] for entry in _waiting(resident_id)] == [a, group, d, e]
    receipt = merge([group, a]).raise_for_error()
    assert receipt["member_message_ids"] == [a, b, c, d, e]
    assert [entry["message_id"] for entry in receipt["items"]] == [receipt["group_message_id"]]
    assert [entry["user_message_id"] for entry in _waiting(resident_id)] == [receipt["group_message_id"]]
    assert merge([group, a]).error["code"] == "instruction.conflict"


def test_merge_all_does_not_skip_incompatible_hidden_items(team):
    from management_portal.society_service.resident import input_scope
    resident_id, (_, a, b, hidden) = _queue(team)
    input_scope.register(resident_id=resident_id, message_id=hidden, actor=ACTOR, profile={})
    result = instruction(team, "MergeMailboxItems", {
        "resident_id": resident_id, "message_ids": [a, b], "all_waiting": True,
    })
    assert result.error["code"] == "instruction.conflict"
    assert [entry["user_message_id"] for entry in _waiting(resident_id)] == [a, b, hidden]


def test_auto_merge_hatg_delivery_includes_existing_mixed_queue(team):
    rid, (head, a, b, c) = _queue(team, actors=[ACTOR, team.source["resident_id"], ACTOR, ACTOR])
    changed = instruction(team, "UpdateResidentSettings", {"resident_id": rid, "changes": {"auto_merge": True}})
    assert changed.status == "committed", changed.error
    delivered = instruction(team, "DeliverMessage", {
        "resident_id": rid, "message": {"content_parts": [{"type": "text", "text": "HATG 请求"}]},
    }, actor=team.source["resident_id"])
    assert delivered.status == "committed", delivered.error
    job = resident_execution_work.read(resident_record_domain.find_resident(rid))
    assert job["user_message_id"] == head
    group, = job["queue"]
    assert group["actor"] == rid
    assert [m["user_message_id"] for m in group["mailbox_members"]] == [a, b, c, delivered.result["message_id"]]
    assert "HATG 请求" in group["message"]


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
def test_frozen_group_settles_detached_member(team, terminal):
    rid, (_head, a, b, c) = _queue(team)
    group = instruction(team, "MergeMailboxItems", {"resident_id": rid, "message_ids": [a, b]}).result
    repo = resident_conversation_stream.get_repository()
    with repo.state_store.database.transaction() as conn:
        conn.execute("UPDATE conversation_input_states SET group_id=NULL,group_position=NULL "
                     "WHERE resident_id=%s AND message_id=%s", (rid, b))
    repo.set_input_state(rid, group["group_message_id"], terminal,
                         accepted_members=[{"user_message_id": x} for x in (a, b, c)])
    assert repo.input_state(rid, b)["state"] == terminal
    assert repo.input_state(rid, c)["state"] == "queued"


def test_completed_member_repair_requires_proof_and_does_not_repeat_settlement(team, monkeypatch):
    from management_portal import permission_system
    from management_portal.execution import transaction_facts

    rid, (_, a, b, c) = _queue(team)
    primary = instruction(team, "MergeMailboxItems", {"resident_id": rid, "message_ids": [a, b]}).result["group_message_id"]
    repo = resident_conversation_stream.get_repository()
    repo.set_input_state(rid, primary, "completed")
    with repo.state_store.database.transaction() as conn:
        conn.execute("DELETE FROM resident_mailbox WHERE resident_id=%s AND message_id=%s", (rid, b))
        conn.execute("UPDATE conversation_input_states SET group_id=NULL,group_position=NULL,state='queued' "
                     "WHERE resident_id=%s AND message_id=%s", (rid, b))
    fact = {"kind": "primary", "primary_message_id": primary, "state": "completed",
            "execution_id": "exact", "delivery": "delivered"}
    monkeypatch.setattr(transaction_facts, "execution_input_work_states", lambda *_: {k: fact for k in (primary, b, c)})
    repair = repo.inputs.reconcile_completed_member
    monkeypatch.setattr(permission_system, "allows_roles", lambda *_: False)
    with pytest.raises(PermissionError):
        repair(rid, "exact", b, actor=ACTOR)
    monkeypatch.setattr(permission_system, "allows_roles", lambda *_: True)
    assert not repair(rid, "other", b, actor=ACTOR)
    assert not repair(rid, "exact", c, actor=ACTOR)
    assert repair(rid, "exact", b, actor=ACTOR)
    assert not repair(rid, "exact", b, actor=ACTOR)
    assert repo.input_state(rid, b)["state"] == "completed"
    assert repo.input_state(rid, c)["state"] == "queued"
