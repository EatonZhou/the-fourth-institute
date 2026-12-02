"""Chat installation uses the same scoped grants as its file and graph writes.

:module: resident.identity
:design: decision_0571f3741e23
"""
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
    perms.grant(actor, lineage, "@admin")

    def board():
        return watchboard_domain.get_resident_watchboard(resident, actor)

    def apply(plan, action):
        return run("ApplyLineageChanges", {"lineage_id": lineage, "near_resident_id": resident,
                   "operations": plan[action]}, actor=actor, version=plan["revision"])

    def revoke(entry):
        with perms.store.transaction() as connection:
            perms.store.delete(connection, where="entry_id=%s", parameters=(entry.entry_id,))

    plan = board()["watchboard"]["installation"]
    assert len(plan["files"]) == 6
    graph_denial = perms.deny(actor, lineage, "ApplyLineageChanges:create_wire")
    assert not board()["watchboard_capabilities"]["can_install"]
    assert apply(plan, "install").error["code"] == "instruction.forbidden"
    revoke(graph_denial)

    file_denial = perms.deny(actor, workspace, "UpdateWorkspaceFile")
    assert not board()["watchboard_capabilities"]["can_install"]
    assert run("UpdateWorkspaceFile", plan["files"][0], actor=actor).error["code"] == "instruction.forbidden"
    revoke(file_denial)

    chat = directory_domain.get_resident_session_projection(resident, actor)
    assert chat["watchboard_capabilities"]["can_install"]
    for file in plan["files"]:
        run("UpdateWorkspaceFile", file, actor=actor).raise_for_error()
    apply(plan, "install").raise_for_error()
    installed = board()
    assert installed["watchboard_capabilities"]["can_remove"]
    apply(installed["watchboard"]["installation"], "remove").raise_for_error()
    assert not board()["watchboard_capabilities"]["installed"]
