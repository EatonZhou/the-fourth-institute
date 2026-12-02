"""Shared test fixtures for tau runtime."""

from types import SimpleNamespace
from unittest import mock
import pytest
from management_portal.features.test_framework import tau_runtime
from management_portal.features.test_framework.tau_residents import TauResidentAssignments
from management_portal.society_service.contracts import DOMAIN_METHODS


@pytest.fixture
def configured(tmp_path, monkeypatch):
    from management_portal.society_service.resident import handoff as resident_handoff
    monkeypatch.setattr(resident_handoff, "release_resident", mock.Mock())
    assignments = TauResidentAssignments(tmp_path / "tau-residents.json")
    assignments.record_identity("workbench.panels", resident_id="resident_0123456789ab", lineage_id="lineage_0123456789ab")
    original = assignments.assignment("workbench.panels")
    assignment = assignments.configure(["workbench.panels"], backend_route_id="five", service_tier="priority", changed_by="resident_aaaaaaaaaaaa")[0]
    state = SimpleNamespace(
        options={"source": {"provider": "codex", "account_id": "one", "generation": "source-generation"}, "restart": {}},
        runtime={"service_tier": ""},
        conversation={"intake_state": "open", "work_state": "idle"},
    )
    resident = mock.Mock(spec=list(DOMAIN_METHODS["resident"]))
    resident.get_resident_restart_options.side_effect = lambda *_args: state.options
    resident.get_resident_state.side_effect = lambda *_args: {"state": {
        "execution_gate": {"state": "open", "account_id": 'registered_' + state.options['source']['account_id']},
        **state.conversation}}
    from management_portal.execution.accounts import accounts
    monkeypatch.setattr(accounts, 'resolve_account_configuration',
                        lambda provider, route: {'account_id': 'registered_' + route, 'backend_route_id': route})

    def restart(_actor, arguments, _key, _version):
        from management_portal.hatg.catalog import declaration

        declaration("RestartSession").validate_arguments(arguments)
        account = arguments.get("account_id", state.options["source"]["account_id"])
        state.options["restart"] = {"status": "accepted", "target": {"account_id": account}}
        return state.options["restart"]

    # Instructions go through the ISA; each mock records (actor, arguments, key, version).
    restart_session = mock.Mock(side_effect=restart)
    update_settings = mock.Mock(side_effect=lambda _actor, arguments, *_: state.runtime.update(arguments["changes"]))
    isa = {
        "RestartSession": restart_session,
        "GetResidentSettings": lambda *_args: {"settings": dict(state.runtime)},
        "UpdateResidentSettings": update_settings,
        "CreateLineage": mock.Mock(side_effect=AssertionError("unexpected CreateLineage")),
    }

    def call(actor, instruction, arguments, *, key="", version=None, entry="web", run_id=""):
        return isa[instruction](actor, arguments, key, version)

    from management_portal.hatg import isa_client

    monkeypatch.setattr(isa_client, "call", call)
    monkeypatch.setattr(tau_runtime, "get_society_service", lambda: SimpleNamespace(resident=resident))
    monkeypatch.setattr(tau_runtime, "resolve_application_lineage", lambda **_: "lineage_0123456789ab")
    return SimpleNamespace(assignments=assignments, assignment=assignment, original=original, state=state,
                           resident=resident, restart=restart_session, update_settings=update_settings, isa=isa)
