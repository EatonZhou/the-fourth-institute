"""Society checks the real action slot when temporary AMA delegation is used.

:module: resident.identity
:importance: P1
:design: decision_bd5217d08c09, decision_b820faf42218
"""
from types import SimpleNamespace

import pytest

from management_portal import permission_system
from management_portal.permission_system import personal_ama
from management_portal.society_service.lineage import access_policy as lineage_access_policy; from management_portal.society_service.resident import access as resident_access
from management_portal.society_service.isa import _access_scope
from tests.support.personal_ama_delegation_test_support import world, permissions, lend, AMA, OTHER_AMA, LINEAGE, WORKSPACE, CALLER


@pytest.mark.parametrize("grant,write", [("@read", False), ("@write", True)], ids=["@viewer-False", "@contributor-True"])
def test_handler_scope_retains_actual_read_control_and_delete_actions(world, monkeypatch, grant, write):
    monkeypatch.setattr(resident_access, "actor_can_manage_residents", lambda actor: True)
    record = {"resident_id": AMA, "lineage_id": LINEAGE, "personal_owner_id": "owner"}
    lend(world, a=grant)
    delegated = True
    delegated_write = write and delegated
    # The same owner predicate is used by legacy domain entry points. ISA
    # carries its exact slot through that predicate without lending identity.
    for instruction, expected in [("GetResident", True), ("GetSessionRestart", True),
                                  ("RestartSession", False), ("CancelInput", write), ("DeleteResident", False)]:
        inv = SimpleNamespace(declaration=SimpleNamespace(name=instruction),
                              call=SimpleNamespace(arguments={"resident_id": AMA}))
        assert _access_scope(lambda inv: resident_access.can_manage_resident(record, CALLER))(inv) is (expected and delegated)
    # Scope is reset after the handler: generic 'manage' cannot imply a
    # particular mutation, even when OPEN would otherwise allow everything.
    assert not resident_access.can_manage_resident(record, CALLER)
    assert resident_access.resident_visible_to_actor(record, CALLER) is delegated
    allowed = resident_access.resident_allows(record, CALLER)
    assert allowed["RestartSession"] is False and not allowed["ApplyLineageChanges"]
    from management_portal.society_service.resident import protocol as resident_protocol
    monkeypatch.setattr(resident_protocol.resident_execution_provider, "provider_for", lambda record: SimpleNamespace(
        capabilities=SimpleNamespace(supports_active_turn_input=True, supports_media=True, local_tools=True)))
    assert resident_protocol._conversation_controls(SimpleNamespace(record=record), CALLER,
        {"active_message_id": "msg_working"}, allowed=True)["can_stop"] is delegated_write
    assert not resident_access.can_manage_resident({**record, "resident_id": OTHER_AMA}, CALLER, operation="read")
    assert not personal_ama.reaches(CALLER, "owner", LINEAGE)
    assert not personal_ama.reaches(CALLER, "owner", WORKSPACE)
def test_file_and_lineage_changes_use_precise_resource_and_action(world, monkeypatch):
    monkeypatch.setattr(lineage_access_policy, "actor_can_manage_lineages", lambda actor: True)
    lineage = {"lineage_id": LINEAGE, "lineage_membership": "personal", "created_by": "owner"}
    lend(world, resource=LINEAGE)
    assert lineage_access_policy.actor_can_manage_lineage(lineage, CALLER, operation="read") is (True)
    assert not lineage_access_policy.actor_can_manage_lineage(lineage, CALLER)
    assert not lineage_access_policy.changeable_ids(CALLER, {LINEAGE: "owner"}, "DeleteLineage", "lineage_id")
    assert not lineage_access_policy.file_reaches(CALLER, WORKSPACE, write=False, owner="owner")
    lend(world, resource=WORKSPACE)
    assert lineage_access_policy.file_reaches(CALLER, WORKSPACE, write=False, owner="owner") is (True)
    assert not lineage_access_policy.file_reaches(CALLER, WORKSPACE, write=True, owner="owner")
@pytest.mark.parametrize("visible_home", [False, True])
def test_private_resident_requires_exact_access_even_after_move(world, monkeypatch, visible_home):
    from management_portal.permission_system import temporary
    monkeypatch.setattr(resident_access, "actor_can_manage_residents", lambda actor: True)
    _scheme, engine, _instance = world.implementation.current()
    clock = [engine.clock()]
    monkeypatch.setattr(engine, "clock", lambda: clock[0])
    loan = lend(world, seconds=60)
    from management_portal.society_service.resident import catalog as resident_catalog
    record = {"resident_id": AMA, "lineage_id": LINEAGE, "personal_owner_id": "owner"}
    monkeypatch.setattr(resident_access.get_portal_access_store(), "is_service_actor", lambda actor: True)
    catalog = SimpleNamespace(leader_records=lambda ids: [record])
    teams = [{"lineage_id": LINEAGE, "leader_resident_id": AMA}]
    assert lineage_access_policy.navigation_leaders(catalog, teams, CALLER) == {LINEAGE: AMA}
    monkeypatch.setattr(resident_catalog.get_catalog(), "get_identity_records", lambda ids: [record])
    monkeypatch.setattr(resident_catalog, "registration_ready", lambda record: True)
    monkeypatch.setattr(resident_access.resident_lineage_host_port, "actor_lineage_access_records",
                        lambda *args: [{"lineage_id": LINEAGE}] if visible_home else [])
    assert resident_access.visible_resident_records([AMA], CALLER, "portal") == [record]
    assert not personal_ama.reaches(CALLER, "owner", LINEAGE)
    clock[0] = loan["expires_at"]
    assert lineage_access_policy.navigation_leaders(catalog, teams, CALLER) == {}
    assert resident_access.visible_resident_records([AMA], CALLER, "portal") == []
    replacement = lend(world, seconds=60)
    assert resident_access.visible_resident_records([AMA], CALLER, "portal") == [record]
    temporary.revoke(engine.store, replacement["credential_id"], actor="owner")
    assert lineage_access_policy.navigation_leaders(catalog, teams, CALLER) == {}
    assert resident_access.visible_resident_records([AMA], CALLER, "portal") == []
    assert not personal_ama.reaches(CALLER, "owner", LINEAGE)

def test_ordinary_resident_actions_share_actor_check(monkeypatch):
    calls = []
    def active(actor):
        calls.append(actor)
        return True

    monkeypatch.setattr(resident_access, "actor_can_manage_residents", active)
    monkeypatch.setattr(permission_system, "allows_each",
                        lambda actor, names, args: {name: name == "SetIntakeOpen" for name in names})
    allowed = resident_access.resident_allows({"resident_id": CALLER}, "viewer",
                                             actions=("SetIntakeOpen", "RestartSession"))
    assert allowed == {"SetIntakeOpen": True, "RestartSession": False}
    assert calls == ["viewer"]
