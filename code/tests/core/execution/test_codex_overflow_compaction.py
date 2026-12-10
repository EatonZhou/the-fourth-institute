"""
:module: platform.core
"""
import hashlib
import json
from types import SimpleNamespace

import pytest

from management_portal.execution.providers.codex.overflow_compaction import _carry_items, carry_proof, matches_carry, projected_items


def test_compact_projection_keeps_order_media_and_source(tmp_path):
    text = "旧记录" * 5000
    image = {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
    tool = {"type": "function_call_output", "call_id": "a", "output": [
        {"type": "input_text", "text": text}, image,
    ]}
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "继续"}]}
    source = tmp_path / "rollout"
    before = "".join(json.dumps({"type": "response_item", "payload": i}) + "\n" for i in [tool, user])
    source.write_text(before)
    reduced, last = projected_items(source)
    assert last == user
    assert reduced["output"][1] == image
    assert hashlib.sha256(text.encode()).hexdigest() in reduced["output"][0]["text"]
    assert reduced["call_id"] == "a"
    assert source.read_text() == before


def test_compaction_keeps_provider_checkpoint_and_user_media_in_sequence():
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x" * 2048}]}
    image = {**user, "content": [{"type": "input_image", "image_url": "data:image/png;base64,AA=="}]}
    checkpoint = {"type": "compaction", "encrypted_content": "new"}
    carry = _carry_items([user, image], [user, user, image, checkpoint, image])
    assert carry[0] == user and "identical to compacted message 1" in carry[1]["content"][0]["text"]
    assert carry[2:] == [image, checkpoint, image]
    proof = carry_proof(carry)
    assert matches_carry(SimpleNamespace(replacement_history=[{"type": "additional_tools"}, *carry]), proof)
    assert not matches_carry(SimpleNamespace(replacement_history=carry[1:]), proof)
    with pytest.raises(ValueError, match="new encrypted"):
        _carry_items([checkpoint], [checkpoint])


def test_retained_instructions_can_be_interleaved_with_native_header():
    instruction = {"type": "message", "role": "developer", "content": []}
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "continue"}]}
    env = {**user, "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}
    checkpoint = {"type": "compaction", "encrypted_content": "verified"}
    body = [user, user, checkpoint]
    proof = carry_proof([instruction, *body])
    header = [{"type": "additional_tools"}, instruction, env]
    for items, expected in [
        (header + body, True), ([env, *body], False),
        (header + [user] + body, False), (header + body[1:], False),
        (header + [user, env, user, checkpoint], False),
        (header + [user, user, {**checkpoint, "encrypted_content": "other"}], False),
    ]:
        assert matches_carry(SimpleNamespace(replacement_history=items), proof) is expected


def test_compaction_windows_keep_order_and_open_tool_exchanges():
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    user = {"type": "message", "role": "user"}
    exchange = [{"type": "function_call", "call_id": "call"}, user,
                {"type": "function_call_output", "call_id": "call"}]
    assert list(_compaction_windows([*exchange, user], target_tokens=1)) == [exchange, [user]]


def test_staged_windows_accept_complete_history_without_large_tool_outputs(tmp_path):
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    source = tmp_path / "rollout"
    messages = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": str(i) * 2000}]}
                for i in range(4)]
    source.write_text("".join(json.dumps({"type": "response_item", "payload": item}) + "\n" for item in messages))
    assert list(_compaction_windows(projected_items(source), target_tokens=750)) == [messages[:2], messages[2:]]


def test_compaction_waiter_receives_its_failed_terminal_turn():
    from management_portal.execution.providers.codex_app_server_events import CodexEventRouter
    from management_portal.execution.providers.codex_app_server_protocol import CompactWaiter, CodexRemoteCompactOverflow

    waiter = CompactWaiter("thread")
    observe = CodexEventRouter._observe_compaction
    observe(waiter, "turn/started", {"turn": {"id": "compact"}}, None)
    for turn_id in ("earlier", "compact"):
        turn = {"id": turn_id, "status": "failed", "error": {"codexErrorInfo": "contextWindowExceeded"}}
        observe(waiter, "turn/completed", {"turn": turn}, None)
        assert waiter.event.is_set() == (turn_id == "compact")
    assert isinstance(waiter.error, CodexRemoteCompactOverflow)
    assert waiter.error.turn_id == "compact"


def test_automatic_import_compacts_prefix_only_and_archives_scratch(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from management_portal.execution.providers.codex.overflow_compaction import compact_import
    client = Mock()
    client.start_thread.return_value = {"thread": {"id": "scratch"}}
    backend = Mock()
    backend._compaction_wait_options.return_value = {}
    checkpoint = {"type": "compaction", "encrypted_content": "encrypted summary"}
    backend._latest_compaction.return_value = SimpleNamespace(replacement_history=[checkpoint])
    session = SimpleNamespace(client=client, thread_id="live", route="route", provider_cancelled=lambda: False,
                              request=SimpleNamespace(runtime_options={}, cwd="/tmp"))
    from management_portal.execution.event_projection import append_execution_activity, execution_projection_from_path
    path = tmp_path / "activity.jsonl"
    updates = []
    def emit(event_type, details):
        append_execution_activity(path, [{"type": event_type, "details": details, "sequence": len(updates) + 1,
                                         "created_at": f"2026-12-10T01:02:0{len(updates)}Z"}])
        view = execution_projection_from_path(path)
        assert view["outputs"] == []
        [activity] = view["runtime_details"]
        updates.append((activity["content"], activity["status"]))
    session.context = SimpleNamespace(emit=emit)
    def user(text):
        return {"role": "user", "type": "message", "content": [{"type": "input_text", "text": text}]}
    items = [user("old history " * 5000), user("recent one"), user("recent two")]
    assert compact_import(session, backend, items, 512) == [checkpoint, *items[1:]]
    assert updates == [("第 1 / 1 批", "running"), ("第 1 / 1 批", "completed")]
    inject, archive = client.request.call_args_list
    assert inject.args == ("thread/inject_items", {"threadId": "scratch", "items": items[:1]})
    assert archive.args == ("thread/archive", {"threadId": "scratch"})

    backend._latest_compaction.return_value = None
    with pytest.raises(RuntimeError, match="did not persist"):
        compact_import(session, backend, items, 512)
    assert updates[-1] == ("第 1 / 1 批", "failed")


def test_long_imported_turn_splits_between_tool_batches():
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    def exchange(call_id):
        return [{"type": "function_call", "call_id": call_id},
                {"type": "function_call_output", "call_id": call_id, "output": "ok"}]

    first, second = exchange("a"), exchange("b")
    items = [first[0], second[0], first[1], second[1]]
    last = exchange("c")
    assert list(_compaction_windows(items + last, target_tokens=1)) == [items, last]


def test_automatic_import_reserves_room_after_counting_current_input():
    from management_portal.execution.providers.codex.history_delivery import fit_import

    history = [{"type": "message", "role": "user", "content": "x" * 2800}]
    checkpoint = [{"type": "compaction", "encrypted_content": "summary"}]
    def compact(items, budget):
        assert items == history
        assert budget == 650
        return checkpoint

    items, _, projection = fit_import(history, 1000, automatic=True, previous_tokens=50,
                                      input_tokens=200, compact=compact)
    assert items == checkpoint
    assert projection == "native_compaction"


def test_historical_replace_projects_only_shared_prefix_and_suffix():
    from management_portal.execution.providers.codex.overflow_compaction import project_append_edits
    prefix, suffix = "a" * 5000, "z" * 6000
    args = {"old_string": prefix + "removed" + suffix, "new_string": prefix + "inserted" + suffix}
    call = {"type": "function_call", "name": "edit", "arguments": json.dumps(args)}
    assert project_append_edits([call]) == [call]  # Earlier import receipts use the append-only projection.
    reduced, = project_append_edits([call], include_replacements=True)
    pair = json.loads(reduced["arguments"])
    assert len(reduced["arguments"]) < 2000
    assert "removed" in pair["old_string"]
    assert pair["old_string"].replace("removed", "inserted") == pair["new_string"]
