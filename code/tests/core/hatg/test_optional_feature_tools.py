"""Optional features use Tool calls while retaining their domain authorization.

:module: isa.instructions
:design: decision_68ec875f4384, decision_3e063aac15b3, decision_9d15ae2053c4
"""

from tests.support.isa_test_support import installed_instruction_store
import pytest

from management_portal.features.home_report import report as home_report; from management_portal.resources import tool_gateway as tools
from management_portal.hatg import routing
from management_portal.hatg.catalog import declaration, instruction_catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding

NOTICE = {
    "CreatePost", "CreateReply", "DeletePost", "DeleteReply", "GetPost",
    "ListNoticeMentionUsers", "ListPosts", "SetPostUnread", "UpdatePost", "UpdatePostMarks", "UpdatePostReadVersion",
}
RESEARCH = {"GetResearchMap", "ListResearchMapChanges", "ApplyResearchMapChanges", "UpdateResearchMapLayout"}
TEMPLATES = {"ListTemplateStore", "GetTemplateStoreItem", "InstallStoreTemplate",
             "InstallStoreTemplateAsNew", "PublishTemplate", "UnpublishTemplate", "UpdateInstalledTemplate"}
CONTEXT = InstructionContext("alice", "web")


def test_feature_capabilities_leave_instruction_discovery_and_keep_permissions(registered_portal_tools):
    from management_portal.permission_system.scheme import repository
    from management_portal.permission_system.scheme.compiler import declared_decisions
    from management_portal.hatg.declarations import decision_elements

    catalog = instruction_catalog()
    tool_catalog = instruction_catalog(scope="tool")
    assert (NOTICE | RESEARCH).isdisjoint(catalog)
    assert TEMPLATES <= catalog.keys()
    for names, module in [(NOTICE, "notice_board"), (RESEARCH, "research_map")]:
        assert {name for name, item in tool_catalog.items() if item.tool == module} == names
        for name in names:
            result = routing.execute(InstructionCall(name, {}), CONTEXT)
            assert result.error["code"] == "instruction.unknown"
            assert f"builtin:{module}" in result.error["message"]
            assert "工具" in result.error["message"]
    found = {item["tool_key"]: item for item in tools.list_tools("alice")["tools"]}
    assert {item["name"] for item in found["builtin:notice_board"]["capabilities"]} == NOTICE
    assert {item["name"] for item in found["builtin:research_map"]["capabilities"]} == RESEARCH
    default = repository.installed(repository.builtin_documents()["default"])
    for name in NOTICE | RESEARCH:
        assert name in declared_decisions()
        for element, _slot in decision_elements(name, tool_catalog[name].decides):
            assert element in default["instructions"]


def test_feature_tool_calls_keep_owner_replay_cas_and_script_results(monkeypatch, registered_portal_tools):
    from management_common.portal.database import portal_database
    from management_portal.features.notice_board import backend as notice_board_backend, web_isa as notice_board_web_isa; from management_portal.features.projects import map_web_isa as research_map_web_isa

    board = notice_board_backend.NoticeBoardBackend()
    monkeypatch.setattr(board, "_sync_permissions", lambda *_a, **_k: None)
    monkeypatch.setattr(notice_board_web_isa, "_board", lambda: board)
    monkeypatch.setattr(research_map_web_isa, "_project", lambda project, actor: {})
    monkeypatch.setattr(research_map_web_isa, "_outputs", lambda *_: {})
    monkeypatch.setattr(research_map_web_isa, "_changed", lambda *_: None)
    from management_portal.features.projects import map_automation as research_map_automation
    monkeypatch.setattr(research_map_automation, "ensure", lambda *_: None)
    checks = []
    def authorize(operation, arguments, context):
        checks.append((operation.name, context.caller))
        if context.caller != "alice":
            raise InstructionError("instruction.forbidden", "Not permitted")
    def version(inv, object_id):
        return notice_board_web_isa.version_of(inv, object_id) if inv.name in NOTICE else None
    handlers = notice_board_web_isa.HANDLERS | research_map_web_isa.HANDLERS
    kernel = InstructionKernel(OwnerBinding("web", handlers=handlers, version_of=version),
        catalog={name: declaration(name, scope="tool") for name in handlers},
        authorize=authorize, store=installed_instruction_store(portal_database(schema="optional_tools")))
    monkeypatch.setattr(routing, "kernel_for", lambda _owner: kernel)
    def call(module, operation, arguments, **extra):
        return tools.execute({"tool": f"builtin:{module}", "operation": operation,
                              "arguments": arguments, **extra}, CONTEXT)
    create = {"title": "A post", "category": "other", "content": "Body"}
    first = call("notice_board", "CreatePost", create, idempotency_key="create-once")
    assert first["status"] == "committed", first
    replay = call("notice_board", "CreatePost", create, idempotency_key="create-once")
    assert replay["call_id"] == first["call_id"] and replay["replayed"]
    assert replay["result"] == first["result"]
    post = first["result"]["post"]["post_id"]
    reply = call("notice_board", "CreateReply", {"post_id": post, "content": "Reply"})
    assert reply["status"] == "committed", reply
    stale = call("notice_board", "UpdatePost", {"post_id": post, "changes": {"content": "stale"}}, expected_version=0)
    assert stale["error"]["code"] == "instruction.version_conflict"
    denied = tools.execute({"tool":"builtin:notice_board", "operation":"GetPost",
                            "arguments":{"post_id":post}}, InstructionContext("bob", "web"))
    assert denied["error"]["code"] == "instruction.forbidden"
    mutation = {"project_id": "FeatureTools", "expected_revision": 0,
                "changes": [{"op": "set_goal", "goal": "Native route"}]}
    changed = call("research_map", "ApplyResearchMapChanges", mutation, idempotency_key="map-once")
    assert changed["status"] == "committed", changed
    map_replay = call("research_map", "ApplyResearchMapChanges", mutation, idempotency_key="map-once")
    assert map_replay["replayed"] and map_replay["result"] == changed["result"]
    args = {"project_id": "FeatureTools", "include_outputs": False}
    read = call("research_map", "GetResearchMap", args)
    script = routing.execute(InstructionCall("GetResearchMap", args), CONTEXT, scope="script")
    assert script.status == "committed" and script.result == read["result"]
    assert ("GetResearchMap", "alice") in checks


def test_saved_report_map_sources_reauthorize_without_instruction_dispatch(monkeypatch):
    from management_portal import permission_system; from management_portal.features.projects import map_web_isa as research_map_web_isa
    allowed, invoked = [True], []
    def authorize(operation, arguments, context, **kwargs):
        assert operation.surface == "tool" and operation.tool == "research_map"
        assert context.caller == "alice"
        if not allowed[0]:
            raise InstructionError("instruction.forbidden", "Revoked")
    monkeypatch.setattr(permission_system, "authorize_instruction", authorize)
    monkeypatch.setattr(research_map_web_isa, "get_research_map",
                        lambda inv: invoked.append(inv.arguments) or {"revision": 2})
    monkeypatch.setattr(home_report, "execute_or_raise",
                        lambda *_a, **_k: pytest.fail("Map reads must call their feature owner"))
    args = {"project_id": "FeatureTools", "include_outputs": False}
    source = {"sources": [{"read": {"instruction": "GetResearchMap", "arguments": args}}]}
    home_report.reauthorize(source, actor="alice")
    assert invoked == [args]
    allowed[0] = False
    with pytest.raises(InstructionError, match="Revoked"):
        home_report.reauthorize(source, actor="alice")
    assert invoked == [args]
