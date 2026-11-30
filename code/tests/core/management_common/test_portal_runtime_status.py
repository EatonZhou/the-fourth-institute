"""
:module: operations.runtime
"""
from __future__ import annotations

from management_portal.runtime import runtime_status


def test_runtime_status_is_independent_of_marker_and_reports_probe_failure(monkeypatch, subtests, isolated_portal_case):
    """成功读取后的状态不受标记影响，读取故障仍可重试。"""
    expected = "tfi.agent-data.v7"
    for actual in ("", "unrecognized-marker", expected):
        with subtests.test(actual=actual), isolated_portal_case():
            monkeypatch.setattr(runtime_status, "_actual_agent_data_schema", lambda: actual)
            payload = runtime_status.portal_runtime_status(expected)
            assert payload["state"] == "ready"
            assert payload["ok"] and payload["ready"]
            assert not payload["terminal"] and not payload["retryable"]
            assert payload["code"] == ""
            assert payload["agent_data"] == {"expected_schema": expected, "actual_schema": actual}
    with subtests.test(contract='test_runtime_status_expects_the_marker_its_store_creates'), isolated_portal_case() as case_path:
        from management_common.agent_data_schema import AGENT_DATA_SCHEMA
        monkeypatch.setenv('PORTAL_EXPECTED_AGENT_DATA_SCHEMA', 'tfi.agent-data.v7')
        monkeypatch.setattr(runtime_status, '_actual_agent_data_schema', lambda: AGENT_DATA_SCHEMA)
        payload = runtime_status.portal_runtime_status()
        assert payload['code'] == ''
        assert payload['agent_data']['expected_schema'] == AGENT_DATA_SCHEMA
    with subtests.test(contract='test_runtime_status_keeps_schema_read_failures_retryable'), isolated_portal_case() as case_path:
        def unavailable():
            raise RuntimeError('database unavailable')
        monkeypatch.setattr(runtime_status, '_actual_agent_data_schema', unavailable)
        payload = runtime_status.portal_runtime_status('tfi.agent-data.v7')
        assert payload['code'] == 'agent_data_schema_unreadable'
        assert payload['ready'] is False
        assert payload['terminal'] is False
        assert payload['retryable'] is True
        assert '继续重试' in payload['message']
