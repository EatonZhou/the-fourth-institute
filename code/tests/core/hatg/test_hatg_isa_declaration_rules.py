"""Catalog tests for the declaration rules of decision_898b8911a2ff ("新增与修改指令").

Each rule is checked against the whole catalog: the decision slots every
instruction declares (``InstructionDeclaration.decides``) and its parameters.
Owner-derived permission arguments are listed explicitly and checked through
the kernel's authorization path as well as the catalog.

:module: isa.instructions
:design: decision_898b8911a2ff, decision_600ae27b0538
"""

from __future__ import annotations

import json
import re

import pytest

from tests.support.hatg_design_support import decision_text
from tests.support.permission_test_support import permissions

from management_portal.hatg import routing
from management_portal.hatg.catalog import declaration, instruction_catalog
from management_portal.hatg.contracts import InstructionContext, InstructionError


# One object has one parameter name in every instruction.
OBJECT_NAMES = {"username": "user_id", "account": "account_id", "project": "project_id",
                "type": "resource_type"}

# decision_8b510cbd9c58: the owner resolves this before asking permission.
# The parametrized kernel test below guards both derivation and rejection.
OWNER_AUTHORIZATION_ARGUMENTS = {"RunScript": {"lineage_id"}}
from management_portal import permission_system


def _argument_slots():
    for name, declaration in instruction_catalog().items():
        for slot in declaration.decides:
            if slot.argument:
                yield name, slot


def test_every_instruction_declares_what_it_is_judged_on():
    """每条指令都声明判定槽，每个判定槽是一个 A 元素

    只有一个槽时 A 元素就是指令名，有多个槽时是“指令:参数”或“指令:固定槽名”；元素名在整个目录中不重复。
    """
    catalog = instruction_catalog(scope="script")
    assert [name for name, declaration in catalog.items() if not declaration.decides] == []
    elements = [element for declaration in catalog.values() for element, _ in declaration.elements]
    assert len(elements) == len(set(elements))
    assert all(declaration.elements[0][0] == name for name, declaration in catalog.items() if len(declaration.decides) == 1)


def test_slot_arguments_are_declared():
    """判定槽引用的每个参数都在指令声明中存在

    槽写的是点分路径时，根参数必须已声明；根参数声明了 properties 时，下一层字段也必须在其中。
    place 中的普通参数路径同样检查；单独用于 resident/personal_space 的 $caller 来自认证上下文。
    """
    catalog = instruction_catalog()
    missing = []
    for name, slot in _argument_slots():
        paths = [slot.argument]
        for related, related_paths in slot.place:
            if "$caller" in related_paths:
                assert related in {"resident", "personal_space"}, name
                assert related_paths == ("$caller",), name
            else:
                paths.extend(related_paths)
        for argument in paths:
            root, *rest = argument.split(".")
            parameter = catalog[name].parameter_map.get(root)
            if parameter is None:
                missing.append((name, argument))
            elif rest and parameter.properties is not None and rest[0] not in parameter.properties:
                missing.append((name, argument))
    assert missing == []


@pytest.mark.parametrize("related,paths", [
    ("project", ("$caller",)),
    ("resident", ("$caller", "fields.project_id")),
    ("personal_space", ("fields.user_id", "$caller")),
])
def test_caller_placement_rejects_other_relations_and_caller_supplied_paths(related, paths):
    """认证落点不能挪到其他关系，也不能混入调用者提交的归属参数。"""
    from dataclasses import replace
    from management_portal.hatg.declarations import On

    declaration = instruction_catalog()["RegisterResource"]
    with pytest.raises(RuntimeError, match=r"\$caller 落点必须单独用于"):
        replace(declaration, decides=(On("resource_type", place={related: paths}),))


def test_authenticated_placement_is_not_an_input_parameter():
    """RegisterResource 的本人归属只能由认证主体推导，不能在 arguments 指定 $caller。"""
    from dataclasses import replace
    from management_portal.hatg.contracts import InstructionError
    from management_portal.hatg.declarations import On

    declaration = instruction_catalog()["RegisterResource"]
    places = dict(next(slot for slot in declaration.decides if slot.place).place)
    assert places["resident"] == places["personal_space"] == ("$caller",)
    assert "$caller" not in declaration.parameter_map
    with pytest.raises(RuntimeError, match="未声明参数"):
        replace(declaration, decides=(On("$caller", "resident"),))
    with pytest.raises(InstructionError):
        declaration.validate_arguments({"resource_type": "report", "fields": {}, "$caller": "someone_else"})


def test_slot_types_and_places_are_registered():
    """判定槽写的资源类型和落点关系都已登记

    types 中的类型在资源类型注册表中（或是 user、project 这类命名对象）；place 的关系对象类型是某条放置规则的关系对象。
    """
    from management_portal.permission_system.scheme import vocabulary

    wrong = [(name, slot.argument) for name, slot in _argument_slots()
             if set(slot.types) - vocabulary.RESOURCE_TYPES
             or {related for related, _paths in slot.place} - vocabulary.PLACE_RELATED]
    assert wrong == []


# The owner fills in the argument the caller may omit before the call is judged (OwnerBinding.authorization_arguments):
# RunScript's Lineage, the one exception decision_898b8911a2ff names to "目标对象用统一 ID 指定，且必填".
DERIVED_BY_OWNER = {"RunScript"}


def _undecided() -> set[str]:
    """Instructions with a legal call that makes no permission request."""
    undecided = set()
    for name, declaration in instruction_catalog(scope="script").items():
        if name in DERIVED_BY_OWNER:
            continue
        slots = declaration.decides
        if any(not slot.argument for slot in slots):
            continue  # A fixed slot is always asked.
        required = {parameter.name for parameter in declaration.parameters if parameter.required}
        required |= OWNER_AUTHORIZATION_ARGUMENTS.get(name, set())
        if any(slot.argument.split(".", 1)[0] in required and not slot.optional for slot in slots):
            continue
        mapped = {slot.argument.split(".", 1)[0] for slot in slots}
        if declaration.one_of and all(mapped & set(group) for group in declaration.one_of):
            continue
        if declaration.any_of and set(declaration.any_of) <= mapped:
            continue
        undecided.add(name)
    return undecided


def test_every_legal_call_makes_a_permission_request():
    """每一种合法的参数组合至少生成一个判定请求

    判定槽的参数必填、有固定槽、每个“恰好给一个”的参数组都含有判定槽的参数，或“至少给一个”的每个参数都有判定槽。
    Owner 从正式调用上下文补齐的参数还须经过下面的真实鉴权路径检查；不能仅因参数可省略就认作免检。
    """
    assert _undecided() == set()

    from management_portal.hatg.catalog import administration
    from management_portal.permission_system.scheme.repository import Schemes

    scheme = Schemes(None).compiled("default")
    original_grants = {
        "GetPortalAccessControl": scheme.slots("CreateUser")[0],
    }
    # Everyone registers an account in the directory Portal makes; looking through the host's own
    # directories is judged on its own elements, with those who administer shared resources.
    host_directories = {"DiscoverProviderAccountDirectories", "BrowseProviderAccountDirectories"}
    assert (scheme.slots("RegisterProviderAccount")[0].a, scheme.slots("RegisterProviderAccount")[0].resource) == ("@free", "@portal")
    for command in administration.DECLARATIONS:
        assert routing.instruction_schema(command.name)["page_access"] == "session"
        slot, = scheme.slots(command.name)
        if command.name in original_grants:
            original = original_grants[command.name]
            assert (slot.a, slot.resource) == (original.a, original.resource)
        elif command.name in host_directories:
            assert (slot.a, slot.resource) == ("@admin", "@shared")
        elif command.name == "GetKnowledgeTagsBinding":
            assert (slot.a, slot.resource) == ("@viewer", "@shared")
        else:
            assert (slot.a, slot.resource) == ("@admin", "@operations")
        assert slot.classified and not slot.argument


@pytest.mark.parametrize("caller,explicit,activation,expected", [
    ("resident_aaaaaaaaaaaa", None, None, "lineage_aaaaaaaaaaaa"),
    ("resident_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb", None, "lineage_bbbbbbbbbbbb"),
    ("script-user", "lineage_bbbbbbbbbbbb", None, "lineage_bbbbbbbbbbbb"),
    ("script-user", None, "lineage_cccccccccccc", "lineage_cccccccccccc"),
    ("script-user", None, None, "需要有效的所属 lineage_id"),
    ("script-user", "lineage_bbbbbbbbbbbb", "lineage_cccccccccccc", "与当前激活不符"),
])
def test_owner_derived_permission_argument_makes_request_or_rejects(monkeypatch, caller, explicit, activation, expected):
    """RunScript 省略所属参数仍对真实 Lineage 生成判定请求，无法确定或冲突时拒绝。

    :design: decision_8b510cbd9c58
    """
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.kernel import InstructionKernel
    from management_portal.permission_system.requests import requests
    from management_portal.permission_system.scheme.compiler import compile_scheme
    from management_portal.permission_system.scheme.repository import builtin_documents
    from management_portal.society_service import isa
    from management_portal.society_service.resident import membership
    from management_portal.society_service.script_runs import service

    monkeypatch.setattr(membership, "lineage_of_resident", lambda resident: {
        "resident_aaaaaaaaaaaa": "lineage_aaaaaaaaaaaa",
    }[resident])
    scheme = compile_scheme(builtin_documents()["default"])
    asked = []

    def authorize(declaration, arguments, context):
        assert context.caller == caller
        asked.extend((request.action, request.resource) for request in requests(scheme, declaration.name, arguments))
        raise PermissionError("permission request inspected")  # Never launch the script.

    kernel = InstructionKernel(isa.binding(), store=None, authorize=authorize)
    arguments = {"path": "/never-launched.py"}
    if explicit:
        arguments["lineage_id"] = explicit
    token = service.ACTIVATION.set({"lineage_id": activation} if activation else {})
    try:
        result = kernel.execute(InstructionCall("RunScript", arguments), InstructionContext(caller=caller, entry="lineage"))
    finally:
        service.ACTIVATION.reset(token)
    if expected.startswith("lineage_"):
        assert asked == [("RunScript", expected)]
        assert "permission request inspected" in result.error["message"]
    else:
        assert asked == []
        assert expected in result.error["message"]


def _records() -> dict[str, dict]:
    from management_portal.permission_system.scheme import vocabulary
    return {item["via"]: item for item in vocabulary.describe()["records"]}


def test_via_slots_name_registered_records_without_types():
    """按记录判定的槽只写已登记的记录字段，不写 types

    via 的值必须是词汇 records 中登记过的“记录.字段”；判定对象由记录给出，槽不再写 types。
    """
    records = _records()
    wrong = [(name, slot.argument) for name, slot in _argument_slots()
             if slot.via and (slot.via not in records or slot.types)]
    assert wrong == []


def test_via_slots_on_records_that_may_be_unowned_have_a_fixed_slot_beside_them():
    """记录可能不属于任何对象时，按它判定的指令另有固定槽

    词汇 records 中标了 may_be_unowned 的字段可能为空，这时 via 槽不生成判定请求（可选与否只管参数没给的情况）；
    没有其他请求的调用按未归类判定，只有管理员能通过。固定槽让这样的调用仍按方案判定。
    """
    unowned = {via for via, item in _records().items() if item["may_be_unowned"]}
    catalog = instruction_catalog()
    wrong = [name for name, slot in _argument_slots() if slot.via in unowned
             and not any(other.fixed for other in catalog[name].decides)]
    assert wrong == []


def test_admin_page_grants_keep_the_original_delegation(permissions):
    from management_portal.web import admin_isa

    actor = "catalog_delegate"
    permissions.users(actor)
    context = InstructionContext(actor, "web")
    def authorize(name):
        admin_isa.authorize(declaration(name), {}, context)

    permissions.grant(actor, "@shared", "CreateUser")
    authorize("GetPortalAccessControl")
    with pytest.raises(InstructionError, match="浏览主机账号目录"):
        authorize("BrowseProviderAccountDirectories")
    # Registering an account is open to everyone and opens no host directory.
    assert permission_system.allows(actor, "RegisterProviderAccount", {})
    permissions.grant(actor, "@shared", "BrowseProviderAccountDirectories")
    authorize("BrowseProviderAccountDirectories")
    with pytest.raises(InstructionError, match="浏览主机账号目录"):
        authorize("DiscoverProviderAccountDirectories")
    permissions.grant(actor, "@shared", "DiscoverProviderAccountDirectories")
    authorize("DiscoverProviderAccountDirectories")
    # A scheme entry for a newly classified operation cannot turn a
    # delegated human into the Portal administrator required by the owner.
    permissions.grant(actor, "@operations", "GetPortalWallScheduling")
    with pytest.raises(InstructionError, match="administrator"):
        authorize("GetPortalWallScheduling")


def test_each_object_has_one_parameter_name():
    """同一对象在所有指令中使用同一个参数名，知识文件写入声明必填的根版本

    User 写 user_id，执行账号写 account_id，Project 写 project_id，资源类型写 resource_type；知识附件创建和主文件重命名按资源合同携带必填的知识根版本。
    """
    catalog = instruction_catalog()
    aliases = sorted((name, parameter.name) for name, declaration in catalog.items()
                     for parameter in declaration.parameters if parameter.name in OBJECT_NAMES)
    assert aliases == []
    repeated = {name for name, declaration in catalog.items() if "expected_version" in declaration.parameter_map}
    root_version_writes = {"CreateKnowledgeFile", "UpdateKnowledgeFileName"}
    assert repeated == root_version_writes | {"SaveKnowledgeDetail"}
    detail = catalog["SaveKnowledgeDetail"]
    assert detail.target == "kb_id" and detail.page_access == "session"
    detail_version = detail.parameter_map["expected_version"]
    assert detail_version.type == "any" and not detail_version.required
    for name in root_version_writes:
        declaration = catalog[name]
        version = declaration.parameter_map["expected_version"]
        assert declaration.target == "resource_id"
        assert version.required and version.type == "integer" and version.minimum == 1


# Changes with no single object to name: a work queue, a Portal instance,
# Portal-wide settings.
# RequestPermission creates credentials from a verified current input; it does
# not modify that message.
WITHOUT_TARGET = {"ClaimResidentSummaryJobs", "RestartPortal",
                  "UpdateExecutionSettings",
                  "RequestPermission",
                  # The authenticated caller owns these preferences and compound keys.
                  "UpdatePortalPreferences", "PutUIAssociation", "RemoveUIAssociation",
                  # Start a job, record feedback, or refresh the installed index.
                  "StartCatalogSemanticSearch", "GenerateWorkbench",
                  "RefreshResourceIndex",
                  # Single installation settings with no object identifier.
                  "UpdatePortalNetworkProxy"}


def test_changes_to_an_existing_object_declare_it_as_target():
    """修改已有对象的指令把目标对象参数声明为 target

    创建与登记指令给出新对象的位置，“恰好给一个”的指令每种对象一个参数；其余修改指令的 target 指向它作用的对象，调用信封的标量 expected_version 按它比较。
    """
    catalog = instruction_catalog()
    batch = catalog["DeletePermissionEntry"]
    assert batch.parameter_map["entry_ids"].required and batch.parameter_map["entry_ids"].type == "array"
    # This delete is a transaction over multiple entries, while the switch
    # updates the single installation setting. Neither has a scalar object CAS.
    switch = catalog["SetPermissionSystemEnabled"]
    assert switch.parameter_map["enabled"].required and switch.parameter_map["enabled"].type == "boolean"
    assert set(switch.parameter_map) == {"enabled"}
    missing = {name for name, declaration in catalog.items()
               if declaration.mutates and not declaration.target and not declaration.one_of
               and not name.startswith(("Create", "Register"))}
    assert missing == WITHOUT_TARGET | {batch.name, switch.name}


def test_watch_instructions_resume_after_the_returned_cursor():
    """Watch 指令都用 after_cursor 续读，每项结果带 cursor

    Harness 工具与命令行客户端把上一项的 cursor 作为 arguments.after_cursor 传回，指令不另起续读参数名。
    """
    catalog = instruction_catalog()
    wrong = {name for name, declaration in catalog.items() if declaration.streaming
             and ("after_cursor" not in declaration.parameter_map or "cursor" not in {item.name for item in declaration.result})}
    assert wrong == set()


# Reads that address positions inside one object, so a caller may start anywhere (the end of a
# trace, a byte in a log, one offset shared by a Trigger Path's four lists): offset/next_offset.
READ_BY_POSITION = {"GetSubagentRun", "GetTriggerPath", "ReadScriptRunOutput", "ReadScriptRunArtifact"}
OTHER_PAGING_NAMES = {"offset", "page_token", "before", "next_offset", "next_page_token", "next_before"}


def test_paged_lists_use_cursor_limit_and_next_cursor():
    """分页读取一组条目的指令都用 cursor 和 limit，结果用 next_cursor，不用 offset、page_token 或 before

    cursor 是上一页 next_cursor 的原样交回。按位置读取一个对象内部序列的三条指令保留 offset。

    :design: decision_898b8911a2ff
    """
    catalog = instruction_catalog()
    # Native pages already deployed in G5 still send these parameters.
    native_compat = {
        "GetConversationIndexPage": ({"page_token", "page_size"}, {"next_page_token"}),
        "GetKnowledgeIndex": ({"offset"}, set()),
        "ListBackpackPrincipals": ({"offset"}, set()),
        "QueryResourceCatalog": ({"offset"}, set()),
        "GetProjectDiscussions": ({"offset"}, {"offset"}),
    }
    wrong = {}
    for name, declaration in catalog.items():
        parameters = set(declaration.parameter_map)
        results = {item.name for item in declaration.result}
        other = (parameters | results) & OTHER_PAGING_NAMES
        if name in native_compat:
            inputs, outputs = native_compat[name]
            assert inputs | {"cursor", "limit"} <= parameters, name
            assert outputs | {"next_cursor"} <= results, name
            other -= inputs | outputs
        if name in READ_BY_POSITION:
            other -= {"offset", "next_offset"}
        if other:
            wrong[name] = sorted(other)
        elif "cursor" in parameters and ("limit" not in parameters or "next_cursor" not in results):
            wrong[name] = ["cursor without limit and next_cursor"]
    assert wrong == {}
    assert all("offset" in catalog[name].parameter_map for name in READ_BY_POSITION)


def test_every_parameter_and_result_field_says_what_it_is():
    """每个参数和结果字段都有说明

    GetInstructionSchema 把说明交给调用者，调用者据此填写参数、读懂结果，不必读处理代码。

    :design: decision_898b8911a2ff
    """
    for name, command in instruction_catalog(scope="script").items():
        schema = routing.instruction_schema(name) if command.surface == "instruction" else command.schema()
        for side in ("parameters", "result"):
            assert [field["name"] for field in schema[side]] == [field.name for field in getattr(command, side)]
            for field in schema[side]:
                assert field["description"].strip(), (name, side, field["name"])


def test_at_least_one_group_rejects_a_call_without_any_of_its_parameters():
    """“至少给一个”的参数组：一个都不给时在入口拒绝，给出任意一个或全部都接受

    :design: decision_898b8911a2ff, decision_22227d0ad075
    """
    declaration = instruction_catalog()["ListPermissionEntries"]
    assert declaration.schema()["any_of"] == ["p", "r"]
    with pytest.raises(InstructionError) as raised:
        declaration.validate_arguments({"a": "@viewer"})
    assert raised.value.code == "instruction.invalid_arguments"
    for arguments in ({"p": "alice"}, {"r": "@portal"}, {"p": "alice", "r": "@portal"}):
        declaration.validate_arguments(arguments)


def test_d066_dry_run_matches_the_documented_exceptions():
    """dry_run 只能出现在 ISA 规范单独列明的指令上。"""
    spec = decision_text("decision_898b8911a2ff")
    clauses = [line for line in spec.splitlines() if line.startswith("- **按指令契约执行。**")]
    assert len(clauses) == 1
    documented = set(re.findall(r"`([A-Z][A-Za-z]+)\(dry_run(?:=true)?\)`", clauses[0]))
    assert "RenameProject" in documented
    actual = {name for name, spec in instruction_catalog().items() if "dry_run" in spec.parameter_map}
    assert actual == documented


@pytest.mark.parametrize(("name", "legacy"), [
    ("ClearContext", ("active_execution_policy",)),
    ("CreateLineage", ("familize",)),
    ("CreateUpload", ("source_address",)),
    ("DeletePermissionEntry", ("entry_id",)),
    ("DeliverMessage", ("user_id", "temporary_credentials", "reply_to_message_id")),
    ("InstallStoreTemplate", ("mode", "target_template_id")),
    ("ListTemplateStore", ("store_id",)),
    ("RelayRequest", ("quota_reviewed", "scope_gap", "scope_reviewed", "recover")),
    ("ResolveRelayedRequest", ("steward_message_id",)),
    ("RestartSession", ("operation", "context_strategy", "active_execution_policy")),
    ("RunWorkspaceHandoff", ("source_resident_id", "target_resident_id")),
    ("SetIntakeOpen", ("resident_id",)),
    ("UpdatePostReadVersion", ("unread",)),
    ("UpdateResidentWorkSummary", ("source_versions", "consolidation")),
])
def test_d066_removed_parameters_are_rejected_by_declarations(name, legacy):
    if name == "UpdatePostReadVersion":
        with pytest.raises(InstructionError, match="builtin:notice_board"):
            declaration(name)
        command = declaration(name, scope="tool")
        assert command.tool == "notice_board"
    else:
        command = declaration(name)
    for parameter in legacy:
        with pytest.raises(InstructionError) as raised:
            command.validate_arguments({parameter: True})
        assert raised.value.code == "instruction.invalid_arguments"
        assert raised.value.details["unknown_arguments"] == [parameter]


def test_d066_fork_and_delivery_enum_values_are_explicit():
    fork = declaration("ForkResident")
    assert set(fork.parameter_map["fork_mode"].enum) == {"full", "compacted", "recent", "message"}
    assert fork.parameter_map["recent_rounds"].type == "integer"
    activation_policy = declaration("DeliverMessage").parameter_map["activation_policy"]
    assert set(activation_policy.enum) == {"enqueue_and_trigger", "attach_to_next"}


def test_d066_prepared_input_declares_optional_credential_identifiers():
    result = {field.name: field for field in declaration("PrepareResidentInput").result}
    assert {name for name, field in result.items() if field.required} == {
        "resident_id", "message_id", "status",
    }
    for name, parameter in (("credential_recipient_id", "principal_id"),
                            ("credential_message_id", "message_id")):
        field = result[name]
        assert field.type == "string" and not field.required
        assert parameter in field.description


@pytest.mark.parametrize(("name", "identifier"), [
    ("CreateContextReset", "resident_id"),
    ("DeletePermissionEntry", "entry_ids"),
    ("DeliverMessage", "resident_id"),
    ("InstallStoreTemplate", "store_id"),
    ("RunWorkspaceHandoff", "handoff_id"),
    ("SetIntakeOpen", "resident_ids"),
])
def test_d066_single_target_endpoints_have_a_required_identifier(name, identifier):
    command = declaration(name)
    assert command.parameter_map[identifier].required
    assert not command.one_of


def test_d066_resource_type_declarations_omit_action_metadata():
    for name in ("GetResourceType", "ListResourceTypes"):
        fields = {field.name for field in declaration(name).result}
        assert fields.isdisjoint({"actions", "resource_actions"}), name


def test_d066_preview_declarations_are_read_only():
    for name in (
        "GetPermissionSchemeActivationPreview", "GetPermissionSchemeCreatePreview",
        "GetPermissionSchemeUpdatePreview", "GetTemplateApplyPreview",
        "GetTemplateCreatePreview", "GetTemplateUpdatePreview",
    ):
        command = declaration(name)
        assert not command.mutates and not command.streaming, name
        assert "dry_run" not in command.parameter_map, name


@pytest.mark.parametrize(("name", "left", "right"), [
    ("GetMailbox", {"resident_id": "resident_aaaaaaaaaaaa"}, {"user_id": "user_example"}),
    ("GetInstructionExecution", {"instruction_id": "inst_example"},
     {"instruction": "ListInstructions", "idempotency_key": "example"}),
])
def test_d066_alternative_arguments_are_declared_and_enforced(name, left, right):
    command = declaration(name)
    assert {frozenset(group) for group in command.schema()["one_of"]} == {
        frozenset(left), frozenset(right),
    }
    for valid in (left, right):
        command.validate_arguments(valid)
    for invalid in ({}, left | right):
        with pytest.raises(InstructionError) as raised:
            command.validate_arguments(invalid)
        assert raised.value.code == "instruction.invalid_arguments"


def test_post_marks_declares_a_partial_update_on_a_post():
    """置顶和精华独立可选，显式 false 是有效更新，必须给出至少一个标记。"""
    with pytest.raises(InstructionError, match="builtin:notice_board"):
        declaration("UpdatePostMarks")
    marks = declaration("UpdatePostMarks", scope="tool")
    assert marks.tool == "notice_board"
    assert marks.target == "post_id"
    assert marks.mutates
    assert [(param.name, param.type, param.required) for param in marks.parameters] == [
        ("post_id", "string", True), ("pinned", "boolean", False), ("featured", "boolean", False),
    ]
    assert marks.schema()["any_of"] == ["pinned", "featured"]
    assert [(field.name, field.type, field.required) for field in marks.result] == [
        ("post", "object", True),
    ]
    post = {"post_id": "post_aaaaaaaaaaaa"}
    with pytest.raises(InstructionError) as raised:
        marks.validate_arguments(post)
    assert raised.value.code == "instruction.invalid_arguments"
    for values in ({"pinned": False}, {"featured": False}, {"pinned": False, "featured": False}):
        marks.validate_arguments(post | values)


@pytest.mark.parametrize(("name", "removed", "replacement", "value"), [
    ("UpdateProviderAccountConfiguration", "model_provider", "changes", "example"),
    ("CreateProviderAccountLogin", "region", "options", "global"),
])
def test_provider_parameters_use_provider_neutral_objects(name, removed, replacement, value):
    """Provider 自有字段随配置或登录选项对象传入，旧顶层参数明确拒绝。"""
    command = declaration(name)
    account = {"account_id": "example-account"}
    assert command.parameter_map[replacement].type == "object"
    command.validate_arguments(account | {replacement: {removed: value}})
    with pytest.raises(InstructionError) as raised:
        command.validate_arguments(account | {replacement: {removed: value}, removed: value})
    assert raised.value.code == "instruction.invalid_arguments"
    assert raised.value.details["unknown_arguments"] == [removed]


def _listed_verbs() -> set[str]:
    section = decision_text("decision_898b8911a2ff").split("### 动词表", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\|\s*`([A-Z][a-z]+)`\s*\|", section, re.M))


def test_instruction_verbs_follow_the_naming_rules():
    """指令名的动词属于命名规则的动词表，动词表不列没有指令使用的动词"""
    used = {re.match(r"[A-Z][a-z]+", name).group(0) for name in instruction_catalog()}
    listed = _listed_verbs()
    assert used - listed == set()
    assert listed - used == set()


def _contract_values(value):
    if isinstance(value, dict):
        return {key: _contract_values(item) for key, item in value.items() if key != "description"}
    if isinstance(value, (list, tuple)):
        return [_contract_values(item) for item in value]
    return value


@pytest.mark.parametrize("name", [
    "QueryResourceCatalog", "ListBackpackPrincipals", "GetKnowledgeIndex",
    "SuggestCatalogResources", "SearchResidentDiscoveries", "GetConversationIndexPage",
    "BrowseProviderAccountDirectories",
])
def test_native_page_sizes_and_positions_are_checked_before_dispatch(name):
    command = declaration(name)
    fixed = {"query": "test"} if name == "SearchResidentDiscoveries" else {}
    command.validate_arguments(fixed)
    for field, minimum in (("limit", 1), ("page_size", 1), ("offset", 0)):
        if field not in command.parameter_map:
            continue
        command.validate_arguments({**fixed, field: minimum})
        with pytest.raises(InstructionError) as raised:
            command.validate_arguments({**fixed, field: minimum - 1})
        assert raised.value.code == "instruction.invalid_arguments"
    maximum = {"ListBackpackPrincipals": 100, "BrowseProviderAccountDirectories": 500}.get(name)
    if maximum:
        command.validate_arguments({**fixed, "limit": maximum})
        with pytest.raises(InstructionError) as raised:
            command.validate_arguments({**fixed, "limit": maximum + 1})
        assert raised.value.code == "instruction.invalid_arguments"


@pytest.mark.parametrize("cursor", ["²", "１２", "-1", "1.0"])
def test_invalid_position_cursors_report_an_instruction_error(cursor):
    with pytest.raises(InstructionError, match="cursor") as raised:
        routing.instruction_page(group="all", cursor=cursor, limit=1)
    assert raised.value.code == "instruction.invalid_arguments"


@pytest.mark.parametrize("name,legacy", [
    ("ListBackpackPrincipals", {"offset": 1}),
    ("QueryResourceCatalog", {"offset": 1}),
    ("GetKnowledgeIndex", {"offset": 1}),
    ("GetProjectDiscussions", {"offset": 1}),
    ("GetConversationIndexPage", {"page_token": "opaque", "page_size": 1}),
    ("BrowseProviderAccountDirectories", {"cursor": "opaque"}),
])
def test_native_paging_resumes_using_the_declared_cursor(name, legacy, monkeypatch):
    from types import SimpleNamespace
    from management_portal import resources
    from management_portal.execution.accounts import directory_discovery
    from management_portal.features.projects import discussion_isa
    from management_portal.hatg.contracts import InstructionCall
    from management_portal.hatg.kernel import Invocation
    from management_portal.resources import isa as resource_isa
    from management_portal.web import admin_isa, native_knowledge_isa, native_view_isa, project_resource_discussions, web_inbox

    token = "opaque" if "page_token" in legacy or "cursor" in legacy else "1"
    fixed = {"project_id": "p"} if name == "GetProjectDiscussions" else {}
    caller = InstructionContext("reader", "web")

    def page(args):
        command = declaration(name)
        command.validate_arguments(args)
        inv = Invocation(command, InstructionCall(name, args), caller, "")
        return handler(inv)

    def result(offset, key):
        return {key: ["second" if offset else "first"], "total": 2, "offset": offset}

    if name == "QueryResourceCatalog":
        owner = SimpleNamespace(query=lambda actor, offset=0, **kw: result(offset, "resources"))
        monkeypatch.setattr(resource_isa, "_service", lambda: owner)
        handler = resource_isa.query_resource_catalog
    elif name == "GetKnowledgeIndex":
        monkeypatch.setattr(native_knowledge_isa, "get_resource_service", lambda: object())
        def index(*, offset, **kw):
            return {**result(offset, "items"), "page": {"has_more": not offset, "next_offset": offset + 1}}
        monkeypatch.setattr(native_knowledge_isa.resource_views, "knowledge_index", index)
        handler = native_knowledge_isa.index
    elif name == "GetProjectDiscussions":
        monkeypatch.setattr(resources, "get_resource_service", lambda: object())
        monkeypatch.setattr(project_resource_discussions, "list_discussions",
                            lambda service, actor, project, offset: result(offset, "items"))
        handler = discussion_isa.get_project_discussions
    elif name == "ListBackpackPrincipals":
        def catalog(actor, *, offset=0, **kw):
            return {**result(offset, "residents"), "has_more": not offset}
        monkeypatch.setattr(native_view_isa, "_backpack", lambda: SimpleNamespace(catalog=catalog))
        handler = native_view_isa.backpack_principals
    elif name == "BrowseProviderAccountDirectories":
        monkeypatch.setattr(directory_discovery, "browse",
                            lambda path, cursor, limit: {"next_cursor": "" if cursor else token})
        handler = admin_isa.browse_directories
    else:
        monkeypatch.setattr(web_inbox, "_agent_conversation_payload",
                            lambda actor, page_size, page_token="": {"next_page_token": "" if page_token else token})
        handler = native_view_isa.conversation_page

    first = page({**fixed, "limit": 1})
    assert first["next_cursor"] == token
    last = page({**fixed, "limit": 1, "cursor": first["next_cursor"]})
    assert not last.get("next_cursor")
    assert last == page({**fixed, "limit": 1, **legacy})

def test_knowledge_page_retains_normal_operations_after_archive_retirement():
    from management_portal.hatg.catalog import instruction_catalog
    catalog = instruction_catalog()
    assert {"GetKnowledgeIndex", "GetKnowledgeGraph", "GetKnowledgeItem", "GetKnowledgeDetail",
            "SaveKnowledgeDetail", "DeleteKnowledgeDetail", "GetKnowledgeChat", "PrepareKnowledgeChat"} <= catalog.keys()
    assert {"ListKnowledgeArchives", "CreateKnowledgeArchive", "GetKnowledgeArchive",
            "SendKnowledgeArchiveMessage", "UpdateArchiveCandidates", "GenerateArchiveDrafts",
            "SaveArchiveDraft", "ApplyArchiveDrafts", "DeleteKnowledgeArchive"}.isdisjoint(catalog)


def test_catalog_refreshes_all_scopes_and_keeps_caller_indexes_separate(monkeypatch):
    from types import SimpleNamespace
    from management_portal.hatg import catalog
    from management_portal.hatg.declarations import FIXED, InstructionDeclaration
    from management_portal.tools.tool_contracts import ToolDeclaration, permission_catalog, tool_declarations
    from management_portal.tools.tool_mounts import builtin_modules

    operation = InstructionDeclaration("ListExamples", "examples", "web", "Examples", decides=FIXED)
    capability = ToolDeclaration(name="ReadExample", tool="examples", description="Read", decides=FIXED)
    extra = {"isa.instructions": SimpleNamespace(CATEGORIES={"examples": "示例"}, DECLARATIONS=(operation,)),
             "tools.declarations": SimpleNamespace(DECLARATIONS=(capability,))}
    installed = catalog.contributions
    original = instruction_catalog()
    assert "examples" not in builtin_modules()

    def contributions(hook):
        return installed(hook) + ((("examples", extra[hook]),) if hook in extra else ())

    try:
        with monkeypatch.context() as patch:
            patch.setattr(catalog, "contributions", contributions)
            patch.setattr(catalog, "entry_ports", lambda: SimpleNamespace(native_providers=lambda: ("demo",)))
            instruction_catalog.cache_clear()
            assert declaration("CreateResident").parameter_map["provider"].enum == ("demo", "provider_api")
            assert declaration("ListExamples").summary()["category_title"] == "示例"
            assert "examples" in declaration("ListInstructions").parameter_map["category"].enum
            assert instruction_catalog(scope="script") == {**instruction_catalog(), **tool_declarations()}
            assert permission_catalog()["ReadExample"] == declaration("ReadExample", scope="tool")
            assert "examples" in builtin_modules()
            with pytest.raises(InstructionError, match="builtin:examples"):
                declaration("ReadExample")
            with pytest.raises(InstructionError):
                declaration("ListExamples", scope="tool")
            for index in (instruction_catalog(), instruction_catalog(scope="script"),
                          tool_declarations(), catalog.categories()):
                index.clear()
            assert instruction_catalog()["ListExamples"] == operation
            assert tool_declarations()["ReadExample"] == capability
            assert catalog.categories()["examples"] == "示例"
            with pytest.raises(TypeError):
                permission_catalog()["ReadExample"] = operation
    finally:
        catalog.categories.cache_clear()
    assert instruction_catalog() == original
    assert "examples" not in builtin_modules()
    assert "ReadExample" not in permission_catalog()
    assert "examples" not in declaration("ListInstructions").parameter_map["category"].enum


def test_schema_copies_and_permission_requirements_are_per_call(monkeypatch):
    from types import SimpleNamespace
    from management_portal.hatg.contracts import InstructionCall

    roles = iter(("@read", "@admin"))
    ports = SimpleNamespace(instruction_requirement=lambda name: {"requirements": [{"a": next(roles)}]})
    monkeypatch.setattr(routing, "entry_ports", lambda: ports)
    call = InstructionCall("GetInstructionSchema", {"instruction": "CreateResident"})

    def read(actor):
        schema = routing.execute(call, InstructionContext(actor, "web")).raise_for_error()["schema"]
        return schema, {p["name"]: p for p in schema["parameters"]}

    schema, fields = read("reader")
    assert schema["permission"]["requirements"][0]["a"] == "@read"
    fields["settings"]["properties"]["prompt_injection"]["properties"].clear()
    fields["provider"]["enum"].clear()
    fields["workspace_paths"]["items"].clear()
    declaration("CreateResident").parameter_map["settings"].properties["prompt_injection"].clear()
    second, fields = read("other")
    assert second["permission"]["requirements"][0]["a"] == "@admin"
    assert "preset" in fields["settings"]["properties"]["prompt_injection"]["properties"]
    assert "provider_api" in fields["provider"]["enum"]
    assert fields["workspace_paths"]["items"] == {"type": "string"}


def test_tool_input_schema_and_isa_parameters_are_independent():
    from dataclasses import replace
    from management_portal.hatg.declarations import P, R
    from management_portal.tools.tool_contracts import ToolDeclaration

    tool = ToolDeclaration(name="ReadExample", tool="examples", description="Read",
                           parameters=(R("rows", "array", items={"enum": ["x"]}, max_length=8), P("value", "any")))
    schema = tool.schema()
    inputs = schema["input_schema"]["properties"]
    assert "type" not in inputs["value"]
    assert inputs["rows"]["maxLength"] == 8
    inputs["rows"]["items"]["enum"].clear()
    assert schema["parameters"][0]["items"]["enum"] == ["x"]
    schema["parameters"][0]["items"].clear()
    assert tool.schema()["input_schema"]["properties"]["rows"]["items"]["enum"] == ["x"]
    changed = replace(tool, parameters=(R("key"),))
    assert changed.schema()["input_schema"]["required"] == ["key"]
    assert set(changed.schema()["input_schema"]["properties"]) == {"key"}


def test_argument_validation_keeps_presence_order_and_error_priority():
    from management_portal.hatg.declarations import InstructionDeclaration, P, R

    spec = InstructionDeclaration("ReadExample", "resource", "web", "Read",
                                  parameters=(R("value", "any"), R("key"), R("note", allow_empty=True),
                                              P("limit", "integer", minimum=1)))
    spec.parameter_map.clear()
    valid = {"value": None, "key": "key", "note": ""}
    spec.validate_arguments(valid)
    with pytest.raises(InstructionError) as error:
        spec.validate_arguments({"z": 1, "a": 1, "limit": False})
    assert error.value.details["unknown_arguments"] == ["a", "z"]
    with pytest.raises(InstructionError) as error:
        spec.validate_arguments({"key": "", "note": None, "limit": False})
    assert error.value.details["missing_arguments"] == ["value", "key", "note"]
    with pytest.raises(InstructionError) as error:
        spec.validate_arguments({**valid, "limit": False})
    assert error.value.details["invalid_arguments"] == [{"argument": "limit", "reason": "应为 integer"}]


def test_catalog_call_and_receipt_detach_nested_payloads():
    from management_portal.hatg.contracts import InstructionCall, InstructionResult

    class LocalList(list):
        pass

    fields = LocalList(declaration("ListInstructions").schema()["parameters"])
    call = InstructionCall("ReadExample", {"fields": fields, "nested": [fields]})
    fields.clear()
    call.to_payload()["arguments"]["fields"].clear()
    assert call.arguments["fields"] and call.arguments["fields"] is call.arguments["nested"][0]
    result = InstructionResult("id", "ReadExample", "committed", result=call.arguments)
    wire = result.to_payload()
    reply = InstructionResult.from_payload(wire)
    wire["result"]["nested"][0].clear()
    assert result.result["fields"] and reply.result["fields"]
    assert isinstance(reply.result["fields"], LocalList)
    assert reply.result["fields"] is reply.result["nested"][0]
