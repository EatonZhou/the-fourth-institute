"""Completed provider messages keep their native identity across Worker replacement."""
import threading
from unittest.mock import Mock

from management_portal.execution.providers.opencode_bridge import Bridge, Turn
from tests.support.kimi_code_client_test_support import ScriptedKimiCodeClient, _snapshot, live_answer


def test_opencode_poll_and_replay_keep_native_text_parts(tmp_path):
    bridge = Bridge.__new__(Bridge)
    bridge.session_id = "bridge-session"
    bridge.state = {"opencode_session_id": "native-session", "turns": {"turn": {}}}
    bridge.state_path = tmp_path / "state.json"
    bridge.roles = {}
    bridge.lock = threading.RLock()
    bridge.server = Mock()
    bridge.subagent_steps = Mock(return_value=[])
    bridge.window = Mock(return_value=0)
    seen = []
    turn = Turn("turn", seen.append, None)
    turn.previous_messages.add("previous")
    turn.done.set()

    def assistant(message_id, *parts):
        return {"info": {"id": message_id, "role": "assistant", "finish": "stop"},
                "parts": [{"type": "text", "id": part_id, "text": "same", "messageID": message_id}
                          for part_id in parts]}

    messages = [assistant("previous", "old"), assistant("current", "part-a", "part-b")]
    bridge.roles["current"] = "assistant"
    for event in bridge.translate(turn, {**messages[-1]["parts"][0], "time": {"end": 3}}, "native-session"):
        bridge.notify(turn, event)
    bridge.server.request.return_value = messages
    result = bridge._outcome(turn)
    assert result["response"] == "same\nsame"

    def completed(rows):
        return [item for row in rows if (item := bridge._model_item(row["event"]))]

    assert [item["id"] for item in completed(seen)] == ["part-a", "part-b"]
    replay = []
    bridge._replay(turn.id, bridge.state["turns"][turn.id], replay.append)
    assert completed(replay) == completed(seen)


def test_kimi_handover_retries_observed_final_with_same_item_id(tmp_path):
    client = ScriptedKimiCodeClient([_snapshot(seq=0, busy=False),
                                    _snapshot(seq=2, busy=False, reason="completed",
                                              messages=[{"id": "user-1", "prompt_id": "prompt-1"}])], tmp_path)
    client.live_frames = live_answer("original")
    saved = []
    events = []
    client.run_turn(session_id="session", prompt="go", checkpoint_final=saved.append, event_callback=events.append)
    final = saved[-1]["kimi_final"]
    assert final in events
    client.live_frames = live_answer("replayed frame")
    client.snapshots.append(_snapshot(seq=2, busy=False, reason="completed"))
    replay = []
    result = client.run_turn(session_id="session", turn_id="prompt-1", prompt="", reattach_turn=True,
                             observed_final=final, event_callback=replay.append)
    assert [event for event in replay if event["method"] == "item/completed"] == [final]
    assert not any(event["method"] == "item/agentMessage/delta" for event in replay)
    assert result.response == "original"


def test_claude_completion_only_emits_observed_assistant_text():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from tests.support.claude_sdk_support import load_claude_module

    ClaudeTurn = load_claude_module("claude_code_daemon").ClaudeTurn

    turn = ClaudeTurn.__new__(ClaudeTurn)
    turn.handle = SimpleNamespace(session_id="session")
    turn.turn_id = "turn"
    turn.emit = AsyncMock()
    turn.result = SimpleNamespace(is_error=False, result="result receipt", usage={}, model_usage={}, duration_ms=1)
    turn.answered = []
    turn.pending_text_items = [{"id": "item", "type": "agentMessage", "text": "model text"}]
    result = asyncio.run(turn._complete())
    assert result["response"] == "result receipt"
    assert turn.emit.await_args_list[0].args[0]["params"]["item"] == {
        "id": "item", "type": "agentMessage", "text": "model text", "phase": "final_answer"}
    turn.emit.reset_mock()
    asyncio.run(turn._complete())
    assert [call.args[0]["method"] for call in turn.emit.await_args_list] == ["turn/completed"]


def test_claude_failed_replay_keeps_items_and_does_not_block_other_turns():
    import asyncio
    import pytest
    from unittest.mock import AsyncMock
    from tests.support.claude_sdk_support import load_claude_module

    module = load_claude_module("claude_code_daemon")

    async def scenario():
        daemon = module.ClaudeCodeDaemon()
        item = {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "id": "item", "text": "answer"}}}

        async def run(params, emit):
            await emit(item)
            return {"turn_id": params["turn_id"]}

        daemon._run_turn_once = run
        original = {"session_key": "first", "turn_id": "turn"}
        await daemon.run_turn(original, AsyncMock())
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(event):
            entered.set()
            await release.wait()
            raise ConnectionError("replay interrupted")

        retry = asyncio.create_task(daemon.run_turn(original, slow))
        await asyncio.wait_for(entered.wait(), 2)
        other = await asyncio.wait_for(daemon.run_turn(dict(original, session_key="other"), AsyncMock()), 2)
        assert other["turn_id"] == "turn"
        release.set()
        with pytest.raises(ConnectionError, match="replay interrupted"):
            await retry
        replacement = AsyncMock()
        assert await daemon.run_turn(original, replacement) == {"turn_id": "turn"}
        replacement.assert_awaited_once_with(item)

    asyncio.run(scenario())


def test_claude_attach_replays_model_items_even_when_previous_socket_accepted_them():
    import asyncio
    from unittest.mock import AsyncMock
    from tests.support.claude_sdk_support import load_claude_module

    module = load_claude_module("claude_code_daemon")

    async def run():
        connection = module.TurnConnection(AsyncMock(), None)
        event = {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "id": "native-id", "text": "answer"}}}
        await connection.send_event(event)
        connection._detach()
        held = {"method": "turn/completed"}
        await connection.send_event(held)
        replacement = AsyncMock()
        await connection.attach(replacement, None)
        assert [call.args[0] for call in replacement.await_args_list] == [event, held]

    asyncio.run(run())
