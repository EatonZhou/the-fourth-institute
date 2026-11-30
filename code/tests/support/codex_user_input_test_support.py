"""Shared test fixtures for codex user input."""

from __future__ import annotations
from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
from management_portal.execution.providers.codex_app_server_protocol import TurnWaiter


def request_params(blocking=True):
    return {"threadId": "thread-native", "turnId": "turn-native", "itemId": "item-native", "isBlocking": blocking,
            "questions": [{"id": "scope", "header": "范围", "question": "选择范围？", "isSecret": False, "options": [
                {"label": "定向", "description": "只检查相关功能"}, {"label": "全部", "description": "全部检查"}]}]}


def native_client(tmp_path):
    client = CodexAppServerClient(tmp_path / "absent.sock")
    sent, events = [], []
    client.rpc.send = sent.append
    client.user_inputs._send = sent.append
    client.work.turns["thread-native"] = TurnWaiter(thread_id="thread-native", turn_id="turn-native", event_callback=events.append)
    return client, sent, events
