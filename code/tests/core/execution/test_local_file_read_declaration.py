"""Prepared requests use static policy declarations.

:module: execution.providers
"""

from management_portal.execution.providers import catalog as provider_catalog
from management_portal.execution.local_file_read import assess_local_file_read
from tests.support.local_file_read_test_support import invocation


def test_runtime_feature_selection_is_separate_from_policy_assessment(monkeypatch):
    probes = []
    def disabled(provider):
        probes.append(provider)
        return False

    monkeypatch.setattr(provider_catalog, "session_features_enabled", disabled)
    catalog = provider_catalog.AGENT_PROVIDERS
    assert catalog["kimi"].native_questions is False
    assert catalog.declaration("kimi").native_questions is True
    result = assess_local_file_read(invocation("kimi"), path="/unobserved")
    assert result.scope == "file" and result.status != "available"
    assert assess_local_file_read(invocation("unregistered")).reason == "provider_not_registered"
    assert probes == ["kimi"]
