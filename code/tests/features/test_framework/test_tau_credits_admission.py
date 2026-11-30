"""Offline TAU admission against persisted Resident intake.

:module: platform.core
"""
import pytest

from management_portal.features.test_framework import tau_runtime
from tests.support.tau_runtime_test_support import configured  # noqa: F401


@pytest.mark.parametrize("gate", [
    {}, {"state": "closed", "reason": "quota_reserved"},
    {"state": "unknown", "reason": "quota_unknown"},
])
def test_open_executor_runs_without_a_quota_query(configured, monkeypatch, gate):
    from management_portal.execution import service

    def unexpected_query(*args, **kwargs):
        pytest.fail("ordinary TAU preparation requested account observations")

    monkeypatch.setattr(service, "ExecutionService", unexpected_query)
    configured.state.conversation["execution_gate"] = gate
    configured.state.options["source"]["account_id"] = configured.assignment["backend_route_id"]
    configured.state.runtime.update(configured.assignment["runtime_options"])
    result = tau_runtime.prepare_configuration(configured.assignment, cancelled=lambda: False, emit=lambda _: None)
    assert result["ready"]
    configured.restart.assert_not_called()


def test_unconfigured_closed_executor_stops_before_delivery(configured, monkeypatch):
    assignment = {**configured.assignment, "configuration_id": ""}
    configured.state.conversation["intake_state"] = "closed"
    monkeypatch.setattr(tau_runtime, "ensure_module_resident", lambda *args, **kwargs: assignment)
    with pytest.raises(tau_runtime.CaseNotSent, match="未开放接单"):
        tau_runtime.invoke_configured_resident(configured.assignments, metadata={"test_module_id": "workbench.panels"})
    configured.restart.assert_not_called()
