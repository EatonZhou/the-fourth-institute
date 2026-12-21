"""Chat installation uses the same scoped grants as its file and graph writes.

:module: resident.identity
:design: decision_0571f3741e23
"""
from unittest.mock import Mock

from management_common.state.notifications import GenerationClock
from management_portal import permission_system
from management_portal.society_service.read_snapshot import read_snapshot_scope
from management_portal.society_service.resident import directory_domain, watchboard_domain
from tests.support.cross_owner_storage_test_support import owners
from tests.support.isa_test_support import run
from tests.support.permission_test_support import Fact, enable
from tests.support.team_workflow_test_support import team


def test_chat_watchboard_install_and_denial_controls(team, monkeypatch):
    actor = "board-editor"
    lineage = team.lineage_id
    resident = team.target["resident_id"]
    workspace = team.target["owned_workspace_id"]
    perms = enable(monkeypatch)
    perms.users(actor, category="intern")
    perms.place(Fact("lineage", lineage), Fact("resident", resident, {"lineage": lineage}),
                Fact("workspace", workspace, {"resident": resident}))
    perms.grant(actor, lineage, "@write")

    def board():
        return watchboard_domain.get_resident_watchboard(resident, actor)

    # Hold back notifications. Even then every new Chat must see file,
    # permission and committed definition changes.
    clock = GenerationClock()
    monkeypatch.setattr(watchboard_domain, "generations", lambda _: clock)

    def chat_capabilities():
        clock._healthy()
        with read_snapshot_scope():
            return directory_domain.get_resident_session_projection(resident, actor)["watchboard_capabilities"]

    def apply(plan, action):
        return run("ApplyLineageChanges", {"lineage_id": lineage, "near_resident_id": resident,
                   "operations": plan[action]}, actor=actor, version=plan["revision"])

    def revoke(entry):
        with perms.store.transaction() as connection:
            perms.store.delete(connection, where="entry_id=%s", parameters=(entry.entry_id,))

    plan = board()["watchboard"]["installation"]
    assert len(plan["files"]) == 6
    assert board()["watchboard_capabilities"]["can_install"]
    graph_denial = perms.deny(actor, lineage, "ApplyLineageChanges:create_wire")
    assert not board()["watchboard_capabilities"]["can_install"]
    assert apply(plan, "install").error["code"] == "instruction.forbidden"
    revoke(graph_denial)

    file_denial = perms.deny(actor, workspace, "UpdateWorkspaceFile")
    assert not board()["watchboard_capabilities"]["can_install"]
    assert run("UpdateWorkspaceFile", plan["files"][0], actor=actor).error["code"] == "instruction.forbidden"
    store = watchboard_domain.get_lineage_data_store()
    definitions = Mock(wraps=store.lineage_definition)
    checks = Mock(wraps=permission_system.allows_calls)
    with monkeypatch.context() as observed:
        observed.setattr(store, "lineage_definition", definitions)
        observed.setattr(permission_system, "allows_calls", checks)
        assert not chat_capabilities()["can_install"]
        revoke(file_denial)
        assert chat_capabilities()["can_install"]
        definitions.assert_called_once_with(lineage)
        batches = [call.args[2] for call in checks.call_args_list if call.args[1] == "UpdateWorkspaceFile"]
        assert batches == [plan["files"], plan["files"]]
    for file in plan["files"]:
        run("UpdateWorkspaceFile", file, actor=actor).raise_for_error()
    apply(plan, "install").raise_for_error()
    installed = board()
    assert installed["watchboard_capabilities"]["can_remove"]
    assert chat_capabilities() == installed["watchboard_capabilities"]
    apply(installed["watchboard"]["installation"], "remove").raise_for_error()
    assert not board()["watchboard_capabilities"]["installed"]
    assert not chat_capabilities()["installed"]
