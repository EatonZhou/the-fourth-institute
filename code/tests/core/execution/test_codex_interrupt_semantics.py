"""
:module: platform.core
"""
from __future__ import annotations

from tests.support.codex_interrupt_semantics_test_support import NATIVE_BINARIES, OfflineResponsesServer, native_test_session
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

import pytest

from management_portal.execution.providers.codex_app_server_protocol import CodexTurnInterrupted
from management_portal.execution.providers.codex.backend import CodexBackend, _CODEX_COMPACTION_PROMPT




INTERRUPT_GUIDANCE = "The user interrupted the previous turn on purpose."








@pytest.mark.parametrize("binary_path", NATIVE_BINARIES)
@pytest.mark.parametrize("managed_config", [False, True])
@pytest.mark.parametrize("interrupt_during_tool", [False, True])
def test_native_interrupt_attribution_during_compaction(
    binary_path: str, managed_config: bool, interrupt_during_tool: bool, tmp_path: Path,
) -> None:
    """原生轮次中断后压缩时，托管配置使用 Portal 压缩提示且不带原生中断说明"""
    model_server = OfflineResponsesServer(interrupt_during_tool)
    config = CodexBackend._thread_config({}) if managed_config else {}
    with native_test_session(binary_path, tmp_path, model_server, config) as (client, thread_id, codex_home):
        turn_started = Queue()
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(
                client.run_turn, thread_id, "Inspect the current task state.",
                cwd=str(tmp_path), config=config, turn_started_callback=turn_started.put,
                event_callback=model_server.observe_event,
            )
            try:
                assert model_server.generation_started.wait(10)
                if interrupt_during_tool:
                    assert model_server.tool_started.wait(10), "Native tool did not start"
                client.interrupt_turn(thread_id, turn_started.get(timeout=10))
                with pytest.raises(CodexTurnInterrupted):
                    pending.result(timeout=15)
            finally:
                model_server.release_generation.set()
                if not pending.done():
                    client.close()
        client.compact_thread(thread_id, timeout_seconds=10,
                              no_progress_timeout_seconds=5, status_poll_interval_seconds=0.01)
        model_inputs = json.dumps(model_server.requests[1:])
        assert model_server.requests[1:]
        assert (INTERRUPT_GUIDANCE in model_inputs) is not managed_config
        assert (_CODEX_COMPACTION_PROMPT in model_inputs) is managed_config
        assert ("next LLM" in model_inputs) is not managed_config
        if interrupt_during_tool:
            assert "aborted by user" in model_inputs
        rollouts = list(codex_home.glob(f"sessions/**/*{thread_id}.jsonl"))
        assert len(rollouts) == 1
        history = [json.loads(line) for line in rollouts[0].read_text().splitlines()]
        assert any(record.get("payload", {}).get("type") == "turn_aborted" for record in history)
        assert any(record.get("type") == "compacted" for record in history)
        assert (INTERRUPT_GUIDANCE in json.dumps(history)) is not managed_config


@pytest.mark.parametrize("binary_path", NATIVE_BINARIES)
def test_native_auto_compaction_keeps_one_turn_and_completed_tool(binary_path: str,
                                                                  tmp_path: Path) -> None:
    """原生自动压缩在同一轮内完成，保留已完成的工具结果且不产生中断"""
    from unittest import mock

    model_server = OfflineResponsesServer(False, auto_compaction=True)
    config = CodexBackend._thread_config({"config_overrides": {
        "model_auto_compact_token_limit": 50_000,
        "model_auto_compact_token_limit_scope": "total",
    }})
    with native_test_session(binary_path, tmp_path, model_server, config) as (client, thread_id, codex_home):
        turn_ids: list[str] = []
        with mock.patch.object(client.rpc, "request", wraps=client.rpc.request) as requests:
            result = client.run_turn(
                thread_id, "Complete the tool operation and report the result.",
                cwd=str(tmp_path), config=config, turn_started_callback=turn_ids.append,
                event_callback=model_server.observe_event,
            )
        methods = [call.args[0] for call in requests.call_args_list]
        assert "turn/interrupt" not in methods
        assert "thread/compact/start" not in methods
        assert methods.count("turn/start") == 1
        assert len(turn_ids) == 1
        assert result.turn_id == turn_ids[0]
        assert result.response == "NATIVE_TEST_DONE"
        assert len(model_server.requests) == 3
        assert _CODEX_COMPACTION_PROMPT in json.dumps(model_server.requests[1])
        assert "NATIVE_TOOL_DONE" in json.dumps(model_server.requests[1])
        assert "NATIVE_COMPACT_SUMMARY" in json.dumps(model_server.requests[2])
        model_inputs = json.dumps(model_server.requests)
        assert INTERRUPT_GUIDANCE not in model_inputs
        assert "aborted by user" not in model_inputs
        assert any(event.get("params", {}).get("item", {}).get("type") == "contextCompaction"
                   for event in model_server.events)
        assert any(event.get("params", {}).get("item", {}).get("exitCode") == 0
                   for event in model_server.events)
        rollouts = list(codex_home.glob(f"sessions/**/*{thread_id}.jsonl"))
        assert len(rollouts) == 1
        history = [json.loads(line) for line in rollouts[0].read_text().splitlines()]
        assert any(record.get("type") == "compacted" for record in history)
        assert not any(record.get("payload", {}).get("type") == "turn_aborted" for record in history)
