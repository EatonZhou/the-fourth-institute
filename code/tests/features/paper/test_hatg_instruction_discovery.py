"""按任务发现 ISA 能力，保留对象分类和调用权限边界。

:module: isa.instructions
:design: decision_aa4fdbac8364, decision_898b8911a2ff
"""
from tests.support.hatg_instruction_discovery_test_support import D066_RETIRED_INSTRUCTIONS, RETIRED_PLAN_INSTRUCTIONS
import pytest

from management_portal.hatg import routing
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionContext
from management_portal.hatg.declarations import DISCOVERY_GROUPS, decision_elements
from management_common.isa_tool_metadata import instruction_tool_description

CONTEXT = InstructionContext(caller="resident_aaaaaaaaaaaa", entry="harness")

D066_NEW_INSTRUCTIONS = {
    "UpdateFacadeMembers", "CheckRelayTarget", "RelayMessage", "ResolveRelayedRequest",
    "GetRelayContext", "GetFacadeSummaryInputs", "CreateKnowledgeFile", "UpdateKnowledgeFileName",
    "MoveKnowledgeItems", "UpdateDeviceSshCredential", "DeleteDeviceSshCredential",
    "CheckDeviceSsh", "RunDeviceCommand", "UpdateWorkbenchPage", "UpdateWorkbenchReversePlan",
    "UpdateInstalledTemplate", "InstallStoreTemplateAsNew", "ForwardMessagesToResident",
    "ForwardMessagesToChatroom", "UpdateResidentSummaryConsolidation", "UpdateFacadeSummary",
    "UpdateUserStatus", "UpdateUserCategory", "SetChatroomMuted", "SetPermissionSystemEnabled",
    "CancelResidentRequest", "ListMessageAttempts", "ConfirmComponentScript",
    "CancelComponentScriptDraft", "ConfirmTemplateScript", "CancelTemplateScriptDraft",
    "CheckInstructionPermission", "CreateUploadFromFile", "ReadScriptRunArtifact",
    "SetResourceTypeEnabled", "SetUserNavigationFavorite", "GetTemplateStoreItem",
    "UpdateMailboxItem", "SearchResidentMessages", "SearchChatroomMessages",
    "ListResidentInputHistory", "ListChatroomInputHistory", "DeliverUserMessage",
    "GetPermissionSchemeActivationPreview", "GetPermissionSchemeCreatePreview",
    "GetPermissionSchemeUpdatePreview", "GetTemplateApplyPreview", "GetTemplateCreatePreview",
    "GetTemplateUpdatePreview", "CreateContextReset", "GetLineageChangesPreview", "PrepareResidentInput",
}


def listing(**arguments):
    result = routing.execute({"instruction": "ListInstructions", "arguments": arguments}, CONTEXT)
    assert result.status == "committed"
    return result.result


def names(result):
    return {item["instruction"] for item in result["instructions"]}


def test_default_discovery_has_general_capabilities_and_complete_group_index():
    """默认列日常能力，索引让应用、内部维护、运维能力仍可被发现"""
    result = listing()
    assert {"ListInstructions", "DeliverMessage", "ReadResource", "ApplyLineageChanges"} <= names(result)
    assert not {"ExportPaperBibtex", "MaintainFamilyProgress", "RestartPortal", "SubmitResidentSummary"} & names(result)
    assert {item["group"] for item in result["groups"]} == set(DISCOVERY_GROUPS)
    assert sum(item["count"] for item in result["groups"]) == len(instruction_catalog())
    assert result["guide"] == "/guide/agent.md"


def test_explicit_groups_partition_the_catalog_without_changing_categories():
    """按组展开恰好覆盖当前安装目录，组与对象类别各自保留"""
    groups = [names(listing(group=group)) for group in DISCOVERY_GROUPS]
    assert sum(map(len, groups)) == len(set.union(*groups))
    assert set.union(*groups) == names(listing(group="all")) == set(instruction_catalog())
    for group in DISCOVERY_GROUPS:
        result = listing(group=group, detail=True)
        assert all(item["discovery_group"] == group for item in result["instructions"])
    assert instruction_catalog()["ApplyLineageChanges"].category == "lineage_definition"
    assert instruction_catalog()["ListInstructions"].category == "isa"


def test_category_alone_crosses_groups_and_combined_filter_intersects():
    """现有类别查询仍完整，组加类别只返回交集"""
    assert "GetChatroom" in names(listing(category="discussion"))
    assert names(listing(category="discussion", group="internal")) == set()
    assert names(listing(category="resident", group="internal")) == {
        "RequestResidentSummaryRebuild", "GetResidentSummaryQueue", "ClaimResidentSummaryJobs",
        "SubmitResidentSummary", "ReleaseResidentSummaryJob",
    }


def test_listing_items_are_short_and_paged_by_cursor():
    """目录默认每项只有名称、类别、mutates 和一句短说明，limit/cursor 分页，detail 给完整摘要

    :design: decision_898b8911a2ff
    """
    result = listing(group="all")
    assert "next_cursor" not in result
    assert len(result["instructions"]) == len(instruction_catalog())
    for item in result["instructions"]:
        assert set(item) <= {"instruction", "category", "mutates", "description", "streaming"}
        assert len(item["description"]) <= 61
    seen, cursor = [], ""
    while True:
        page = listing(group="all", limit=100, **({"cursor": cursor} if cursor else {}))
        assert len(page["instructions"]) <= 100
        seen += [item["instruction"] for item in page["instructions"]]
        cursor = page.get("next_cursor", "")
        if not cursor:
            break
    assert seen == [item["instruction"] for item in result["instructions"]]
    full = listing(group="all", detail=True)["instructions"][0]
    assert {"owner", "category_title", "discovery_group"} <= set(full)


def test_short_description_ends_at_a_sentence_or_clause_never_inside_a_word():
    """说明取第一句；过长时在标点或空格处截断"""
    short = routing.short_description
    assert short("读取一个对象。完整说明在后面。") == "读取一个对象。"
    assert short("a" * 10) == "a" * 10
    clause = short("按需发现指令，" + "字" * 30 + "，" + "字" * 80)
    assert clause == "按需发现指令，" + "字" * 30 + "…"
    words = short("Read one object " * 10)
    assert words.endswith("…") and not words[:-1].endswith("Rea")


def test_resident_batch_reads_have_no_count_limit():
    """ListResidentStates、ListResidentRequests、GetResidentSummaries 的 resident_ids 不设个数上限

    :design: decision_eeaf19569e4d
    """
    for name in ("ListResidentStates", "ListResidentRequests", "GetResidentSummaries"):
        parameter = instruction_catalog()[name].parameter_map["resident_ids"]
        assert parameter.max_length is None
        result = routing.execute({"instruction": name, "arguments": {"resident_ids": [f"resident_{i}" for i in range(200)]}}, CONTEXT)
        assert not (result.error and result.error["code"] == "instruction.invalid_arguments"
                    and "长度" in str(result.error.get("message")))


def test_unknown_group_is_rejected():
    """未知组返回参数错误，不悄悄退化为完整目录"""
    result = routing.execute({"instruction": "ListInstructions", "arguments": {"group": "admin"}}, CONTEXT)
    assert result.status == "failed"
    assert result.error["code"] == "instruction.invalid_arguments"


@pytest.mark.parametrize("name", ["EnsurePaperTranslationBinding", "TranslatePaperText"])
def test_retired_translation_has_no_declaration_handler_or_callable_alias(name):
    """已取消实验完全退出目录与handler，旧调用返回未知指令"""
    from management_portal.features.paper.web_isa import HANDLERS
    assert name not in instruction_catalog() and name not in HANDLERS
    for instruction, arguments in [(name, {}), ("GetInstructionSchema", {"instruction": name})]:
        result = routing.execute({"instruction": instruction, "arguments": arguments}, CONTEXT)
        assert result.status == "failed" and result.error["code"] == "instruction.unknown"


def assertion_for_notice_board_tool(discovered, name, *, decision_slot, permission):
    from management_portal.permission_system.scheme import repository
    from management_portal.resources import tool_gateway

    assert name not in discovered
    capability = instruction_catalog(scope="tool")[name]
    assert capability.tool == "notice_board"
    tools = {item["tool_key"]: item for item in tool_gateway.list_tools(CONTEXT.caller)["tools"]}
    assert name in {item["name"] for item in tools["builtin:notice_board"]["capabilities"]}
    [(element, slot)] = decision_elements(name, capability.decides)
    assert element == name and slot.to_dict() == decision_slot
    default = repository.installed(repository.builtin_documents()["default"])
    assert default["instructions"][element] == permission
    for instruction, arguments in ((name, {}), ("GetInstructionSchema", {"instruction": name})):
        result = routing.execute({"instruction": instruction, "arguments": arguments}, CONTEXT)
        assert result.status == "failed" and result.error["code"] == "instruction.unknown", result
        assert "builtin:notice_board" in result.error["message"]


def test_retired_plan_instructions_are_unknown_and_absent_from_discovery(registered_portal_tools):
    """三份收缩计划删除的指令不能通过目录、schema 或旧名调用发现。"""
    discovered = names(listing(group="all"))
    assert not RETIRED_PLAN_INSTRUCTIONS & discovered
    assertion_for_notice_board_tool(
        discovered, "UpdatePostMarks", decision_slot={"fixed": "fixed"},
        permission={"a": "@admin", "r": "@shared"},
    )
    for name in sorted(RETIRED_PLAN_INSTRUCTIONS):
        for instruction, arguments in ((name, {}), ("GetInstructionSchema", {"instruction": name})):
            result = routing.execute({"instruction": instruction, "arguments": arguments}, CONTEXT)
            assert result.status == "failed" and result.error["code"] == "instruction.unknown", name


def test_d066_catalog_discovery_and_retired_calls(registered_portal_tools):
    """新机制可发现，退役指令不能从目录、定向 schema 或调用入口找回。"""
    listed = listing(group="all")
    discovered = names(listed)
    assert D066_NEW_INSTRUCTIONS <= discovered
    assertion_for_notice_board_tool(
        discovered, "SetPostUnread", decision_slot={"argument": "post_id", "types": ["notice"]},
        permission={"a": "@viewer"},
    )
    assert not D066_RETIRED_INSTRUCTIONS & discovered
    assert discovered.isdisjoint({
        "BindTelepusContactForUser", "UnbindTelepusContactForUser",
        "BindTelepusContact", "UnbindTelepusContact",
    })
    assert "resource_actions" not in listed
    assert all("resource_actions" not in item for item in listed["instructions"])
    for name in sorted(D066_RETIRED_INSTRUCTIONS):
        for instruction, arguments in ((name, {}), ("GetInstructionSchema", {"instruction": name})):
            result = routing.execute({"instruction": instruction, "arguments": arguments}, CONTEXT)
            assert result.status == "failed" and result.error["code"] == "instruction.unknown", name


def test_tool_description_supports_discovery_without_catalog_expansion():
    """工具引导按需发现；应用安装和指令增加不扩写工具说明"""
    text = instruction_tool_description()
    assert "ListInstructions" in text and "group=all" in text
    assert "internal" in text and "operations" in text
    assert len(text) < 1400
    assert "ExportPaperBibtex" not in text and "UpdateProviderAccount" not in text
