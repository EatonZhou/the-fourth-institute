"""Society reads the authorized Chat view through the Execution owner.

:module: execution.service
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.service_rpc import agent_data_chat_read
from management_portal.society_service import execution_client


def test_agent_data_chat_read_routes_allowlisted_read_without_changing_page_result():
    expected = {"messages": [{"message_id": "m1"}], "ordinals": [8], "next_before_ordinal": 8}
    calls = []

    class AgentData:
        def read_chat_message_page(self, resident_id, *, before_ordinal, limit):
            calls.append((resident_id, before_ordinal, limit))
            return expected

    result = agent_data_chat_read(SimpleNamespace(agent_data=AgentData()), {
        "method": "read_chat_message_page", "args": ["resident_test"],
        "kwargs": {"before_ordinal": 9, "limit": 1},
    })
    assert result == expected
    assert calls == [("resident_test", 9, 1)]


def test_agent_data_chat_read_rejects_non_read_method():
    with pytest.raises(ValueError, match="Unsupported AgentData Chat read"):
        agent_data_chat_read(SimpleNamespace(agent_data=object()), {
            "method": "reset_provider_context", "args": [], "kwargs": {},
        })


def test_society_chat_read_port_uses_signed_execution_rpc(monkeypatch):
    calls = []
    expected = {"messages": [], "next_before_ordinal": None}

    class Client:
        def request(self, method, params):
            calls.append((method, params))
            return expected

    monkeypatch.setattr(execution_client, "service", lambda: SimpleNamespace(client=Client()))
    result = execution_client.read_agent_chat("read_chat_message_page",
        "resident_test", before_ordinal=4, limit=2,
    )
    assert result == expected
    assert calls == [("agent_data.chat_read", {
        "method": "read_chat_message_page", "args": ["resident_test"],
        "kwargs": {"before_ordinal": 4, "limit": 2},
    })]


def test_history_page_over_the_execution_socket(isolated_portal_case, tmp_path, monkeypatch):
    from tests.support.execution_layer_test_support import _stack, _close

    _, server, thread, _, service = _stack(tmp_path)
    monkeypatch.setattr(execution_client, "service", lambda: service)
    try:
        args = {"limit": 1}
        expected = server.agent_data.read_chat_message_page("resident_000000000001", **args)
        assert execution_client.read_agent_chat("read_chat_message_page", "resident_000000000001", **args) == expected
    finally:
        _close(server, thread)


def test_context_reads_preserve_absent_and_typed_results_over_the_socket(isolated_portal_case, tmp_path):
    from tests.support.execution_layer_test_support import _stack, _close

    _, server, thread, _, service = _stack(tmp_path)
    agent = "resident_000000000001"
    queries = [
        ("agent_context_snapshot", [agent], {"references_only": True}),
        ("delivery_context_snapshot", [agent], {"message_id": ""}),
        ("context_evidence_snapshot", [agent], {}),
        ("latest_provider_session_ref", [agent], {}),
        ("latest_context_compaction", [agent], {}),
        ("message_in_context", [agent, "missing"], {}),
        ("provider_user_prompts", [], {"provider": "codex", "backend_session_id": "missing"}),
        ("message_provider_prompts", [agent, "missing"], {}),
    ]
    try:
        server.agent_data.ensure_agent(agent)
        for method, args, kwargs in queries:
            expected = getattr(server.agent_data, method)(*args, **kwargs)
            actual = service.client.request("agent_data.context_read", {
                "method": method, "args": args, "kwargs": kwargs,
            })
            assert type(actual) is type(expected)
            if method == "context_evidence_snapshot":
                for sample in (actual, expected):
                    assert sample["trace_positions"].pop("sampled_at")
            assert actual == expected
        with pytest.raises(ValueError, match="Context input boundary"):
            service.client.request("agent_data.context_read", {
                "method": "delivery_context_snapshot", "args": [agent], "kwargs": {"message_id": "missing"},
            })
        with pytest.raises(ValueError, match="Unsupported"):
            service.client.request("agent_data.context_read", {"method": "reset_context"})
    finally:
        _close(server, thread)
