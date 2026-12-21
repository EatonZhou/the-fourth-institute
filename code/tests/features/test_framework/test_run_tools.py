"""Run and TAU workbench Tools using isolated records and PostgreSQL.

:module: operations.test-framework
"""
from types import SimpleNamespace

import pytest

from tests.support.permission_test_support import permissions

from management_portal.features.test_framework import api, run_instructions, run_web_isa, service
from management_portal.features.test_framework.catalog import CatalogRepository
from management_portal.hatg import catalog, routing
from management_portal.hatg.contracts import InstructionContext
from management_portal.resources import tool_gateway
from management_portal.web import web_isa


@pytest.fixture
def run_tools(monkeypatch, registered_portal_tools, permissions):
    permissions.users("viewer", "someone", "admin")
    permissions.deny("someone", "@portal", "CancelTestRun")
    permissions.deny("viewer", "@portal", "SetTestAdmission")
    kernel = web_isa.build_kernel()
    kernel.store.install()
    assert run_web_isa.REPLAY_VIEWS.keys() <= kernel.binding.replay_views.keys()
    monkeypatch.setattr(routing, "kernel_for", lambda owner: kernel if owner == "web" else None)

    def call(operation, arguments=None, *, actor="viewer", key=None):
        data = {"tool": "builtin:test_framework", "operation": operation, "arguments": arguments or {}}
        if key:
            data["idempotency_key"] = key
        return tool_gateway.execute(data, InstructionContext(actor, "web"))

    return call


@pytest.fixture
def test_owner(tmp_path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_local.py").write_text('def test_small():\n    """隔离实例定向测试。"""\n    pass\n')
    owner = service.TestFrameworkService(state_root=tmp_path / "test-state")
    owner.catalog = CatalogRepository(root=tmp_path)
    owner.planner.catalog = owner.catalog
    from management_portal.features.test_framework import planner
    monkeypatch.setattr(planner, "ROOT", tmp_path)
    monkeypatch.setattr(api, "service", lambda **_options: owner)
    launches = []
    monkeypatch.setattr(owner.runs, "launch", launches.append)
    monkeypatch.setattr(owner.runs, "recover", lambda *args: [])
    case_id = owner.catalog.query({})[0].id
    return owner, launches, case_id


def result(response, field):
    assert response["status"] == "committed", response
    return response["result"][field]


def error(response, code):
    assert response["status"] == "failed" and response["error"]["code"] == code, response
    return response["error"]


def test_tools_use_registered_owner_and_exact_run_receipts(run_tools, test_owner):
    owner, launches, case_id = test_owner
    assert "StartTestRun" not in catalog.instruction_catalog()
    declarations = catalog.instruction_catalog(scope="tool")
    assert {declarations[entry.name].owner for entry in run_instructions.DECLARATIONS} == {"web"}
    args = {"select": {"case_ids": [case_id]}, "implementation": {"runners": ["pytest"]}}
    plan = result(run_tools("PreviewTestRun", args), "plan")
    assert plan["selected_case_count"] == 1 and plan["campaign"] == ""
    start = run_tools("StartTestRun", plan["request"], key="start-one")
    run_id = result(start, "run")["run_id"]
    retry = run_tools("StartTestRun", plan["request"], key="start-one")
    assert retry["replayed"] and result(retry, "run")["run_id"] == run_id
    assert launches == [run_id] and owner.records.run_ids() == {run_id}
    error(run_tools("StartTestRun", {**plan["request"], "case_id": case_id}, key="start-one"),
          "instruction.idempotency_conflict")
    error(run_tools("GetTestRun", {"run_id": run_id, "actor": "viewer"}), "instruction.invalid_arguments")
    assert result(run_tools("GetTestRun", {"run_id": run_id}, actor="someone"), "run")["created_by"] == "viewer"
    error(run_tools("CancelTestRun", {"run_id": run_id}, actor="someone", key="cancel"), "instruction.forbidden")
    cancel = run_tools("CancelTestRun", {"run_id": run_id}, key="cancel")
    assert result(cancel, "run")["status"] == "cancelling"
    assert run_tools("CancelTestRun", {"run_id": run_id}, key="cancel")["replayed"]
    error(run_tools("DeleteTestRuns", {"run_ids": [run_id]}, key="active"), "instruction.invalid_arguments")
    owner.records.update(run_id, {"status": "cancelled"})
    artifacts = owner.runs.run_root / run_id
    artifacts.mkdir(parents=True)
    (artifacts / "fixture.txt").write_text("isolated")
    deleted = result(run_tools("DeleteTestRuns", {"run_ids": [run_id]}, key="delete"), "deletion")
    assert deleted["deleted_run_ids"] == [run_id]
    replay = run_tools("DeleteTestRuns", {"run_ids": [run_id]}, key="delete")
    assert replay["replayed"] and result(replay, "deletion") == deleted
    error(run_tools("GetTestRun", {"run_id": run_id}), "instruction.not_found")
    assert not artifacts.exists()


def test_tau_rotation_replay_checks_current_membership_without_rotating_again(run_tools, test_owner, monkeypatch):
    from management_portal import society_service
    from management_portal.features.test_framework import tau_residents
    from management_portal.features.test_framework.taxonomy import MODULE_GROUPS

    owner, launches, _ = test_owner
    resident, lineage = "resident_123456789abc", "lineage_123456789abc"
    membership = {(lineage, resident)}

    def check(group, actor):
        if (group, actor) not in membership:
            raise PermissionError("not a current member")

    monkeypatch.setattr(society_service, "get_society_service",
                        lambda: SimpleNamespace(lineage=SimpleNamespace(authorize_lineage_resident_principal=check)))
    monkeypatch.setattr(tau_residents, "TAU_ACTOR", "fixture-test-actor")
    module = MODULE_GROUPS[0].modules[0].id
    args = {"module_id": module, "lineage_id": lineage}
    before = owner.tau_residents.assignment(module)["slot_id"]
    first = result(run_tools("RotateTauResident", args, actor=resident, key="rotate"), "assignment")
    assert first["slot_id"] != before and first["changed_by"] == resident
    replay = run_tools("RotateTauResident", args, actor=resident, key="rotate")
    assert replay["replayed"] and result(replay, "assignment") == first
    membership.clear()
    error(run_tools("RotateTauResident", args, actor=resident, key="rotate"), "instruction.forbidden")
    assert owner.tau_residents.assignment(module)["slot_id"] == first["slot_id"]
    assert not launches


def test_tau_admission_versions_and_admin_revocation(run_tools, permissions):
    from management_common.portal.database import portal_database
    from management_portal.society_service import application_target_configuration as target

    # Seed the isolation namespace only. Admission changes create no Campaign.
    with portal_database(schema="society").transaction() as con:
        con.execute("INSERT INTO lineages (lineage_id) VALUES ('lineage_123456789abc')")
        con.execute("""INSERT INTO application_targets
            (application,lineage_id,revision,admission_paused,reason,updated_by,updated_at)
            VALUES ('tau','lineage_123456789abc',7,TRUE,'fixture','test',now())
            ON CONFLICT (application) DO UPDATE SET lineage_id=EXCLUDED.lineage_id,revision=7,admission_paused=TRUE""")
    assert result(run_tools("GetTestAdmission"), "admission")["can_manage"] is False
    args = {"paused": True, "expected_revision": 7}
    error(run_tools("SetTestAdmission", args, key="member"), "instruction.forbidden")
    error(run_tools("SetTestAdmission", {**args, "paused": "true"}, actor="admin", key="type"),
          "instruction.invalid_arguments")
    first = result(run_tools("SetTestAdmission", args, actor="admin", key="cas"), "admission")
    assert first["configuration"]["revision"] == 8
    replay = run_tools("SetTestAdmission", args, actor="admin", key="cas")
    assert replay["replayed"] and result(replay, "admission") == first
    conflict = error(run_tools("SetTestAdmission", args, actor="admin", key="stale"), "instruction.version_conflict")
    assert conflict["details"]["current_revision"] == 8
    permissions.deny("admin", "@portal", "SetTestAdmission")
    error(run_tools("SetTestAdmission", args, actor="admin", key="cas"), "instruction.forbidden")
    assert target.get("tau")["revision"] == 8


def test_test_tool_uses_authenticated_same_origin_web_entry(run_tools):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.web import asgi
    from tests.support.security_http_support import session_headers, session_resolver

    path = "/api/tools/execute"
    app = Starlette(routes=[Route(path, asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = session_resolver("viewer")
    body = {"tool": "builtin:test_framework", "operation": "GetTestAdmission", "arguments": {}}
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post(path, json=body).status_code == 401
        headers = session_headers()
        assert client.post(path, json=body, headers={**headers, "Origin": "https://foreign.invalid"}).status_code == 403
        read = client.post(path, json=body, headers={**headers, "Origin": "http://localhost"})
        assert read.status_code == 200
        assert result(read.json(), "admission")["can_manage"] is False
