"""Check the installed ISA and the Tools documented in the category Designs.

Design tables define each operation's surface, category, state changes,
streaming behavior, parameters and default permission requirements.

:module: isa.instructions
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pytest

from management_portal.hatg.catalog import categories, instruction_catalog
from management_portal.hatg.declarations import OWNER_MARKS
from tests.support.hatg_design_support import decision_text


CATEGORY_DECISIONS = {
    "resource": "ad3e21094f14",
    "user": "6eac174d85bf",
    "resident": "d19b9909a674",
    "conversation": "2fe6fd5367fb",
    "mailbox": "c54e68a82d7a",
    "resident_execution": "2a3ff353165c",
    "lineage_definition": "4637ca4a69e2",
    "lineage_state": "71ba0494b93e",
    "blackboard": "ed2c1ed5c245",
    "lineage_run": "68215b3a825b",
    "script_run": "8b510cbd9c58",
    "function_block": "5b5653c3eaa5",
    "family": "44cf587c1721",
    "family_internal": "b77fde81e7a0",
    "template": "b04cac4188bb",
    "discussion": "3e063aac15b3",
    "research": "9d15ae2053c4",
    "organization": "6591e7793116",
    "permission": "22227d0ad075",
    "environment": "4527448ad07f",
    "isa": "aa4fdbac8364",
}


@dataclass(frozen=True)
class SpecRow:
    category: str
    tool: str
    state: str
    requirement: str
    arguments: list[str]


def _tables(text, first_column):
    pattern = rf"^(\| {first_column} \|[^\n]*\n(?:\|[^\n]*\|[ \t]*\n?)+)"
    for table in re.findall(pattern, text, re.M):
        lines = table.splitlines()
        columns = [c.strip() for c in lines[0].strip().strip("|").split("|")]
        for line in lines[2:]:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            yield dict(zip(columns, cells, strict=True))


@pytest.fixture(scope="module")
def spec():
    rows = {}
    for category, suffix in CATEGORY_DECISIONS.items():
        overview, arguments = decision_text(f"decision_{suffix}").split("## 参数名契约", 1)
        parameters = {}
        for entry in _tables(arguments, "指令名"):
            name = entry["指令名"].strip("`")
            assert name not in parameters, name
            parameters[name] = re.findall(r"`([a-z][a-z_0-9]*)`", entry["arguments 参数名"])
        covered = set()
        for entry in _tables(overview, "指令"):
            name = entry["指令"].strip("`")
            assert name not in rows, (category, name)
            surface = entry.get("调用入口", "ISA")
            tool = ""
            if surface != "ISA":
                match = re.fullmatch(r"`builtin:([a-z_]+)`", surface)
                assert match, (category, name, surface)
                tool = match[1]
            rows[name] = SpecRow(category, tool, entry["改变状态"], entry["默认方案要求"], parameters[name])
            covered.add(name)
        assert covered and covered == parameters.keys(), (category, covered ^ parameters.keys())
    return rows


def test_catalog_holds_exactly_the_specified_instructions(spec):
    """类别表中的 ISA 与工具操作经各自的正式入口提供。

    :design: decision_898b8911a2ff, decision_aa4fdbac8364
    """
    assert set(instruction_catalog()) == {name for name, row in spec.items() if not row.tool}
    tools = instruction_catalog(scope="tool")
    documented_tools = {row.tool for row in spec.values() if row.tool}
    assert documented_tools == {"notice_board", "research_map"}
    assert {name: item.tool for name, item in tools.items() if item.tool in documented_tools} == {
        name: row.tool for name, row in spec.items() if row.tool
    }


def test_each_instruction_keeps_its_specified_category(spec):
    """每条操作保留领域类别，ISA 类别目录只列有指令的类别。"""
    catalog = instruction_catalog(scope="script")
    for name, row in spec.items():
        assert catalog[name].category == row.category, name
    assert set(categories()) == {row.category for row in spec.values() if not row.tool}


def test_state_changing_and_streaming_flags_follow_the_specification(spec):
    """ISA 指令与类别 Design 中的工具均按各自的读写及流式合同执行。"""
    catalog = instruction_catalog(scope="script")
    for name, row in spec.items():
        command = catalog[name]
        assert row.state in {"是", "否", "否（流式）"}, (name, row.state)
        assert command.streaming == (row.state == "否（流式）"), name
        assert command.mutates == (row.state == "是"), name


@pytest.mark.parametrize("category", sorted(CATEGORY_DECISIONS))
def test_documented_argument_names_match_instruction_schema(category, spec):
    """每个类别在对应公开 schema 上保留完整参数列表及顺序。

    :module: lineage.hatg
    :design: decision_898b8911a2ff
    """
    tools = instruction_catalog(scope="tool")
    for name, row in spec.items():
        if row.category == category:
            command = tools[name] if row.tool else instruction_catalog()[name]
            assert [p["name"] for p in command.schema()["parameters"]] == row.arguments, name


def test_documented_default_scheme_requirements_match_the_default_scheme(spec):
    """逐行核对实际安装的操作对应的 A 等级及固定 R 分类。

    :design: decision_898b8911a2ff, decision_600ae27b0538
    """
    from management_portal.permission_system.scheme.compiler import compile_scheme
    from management_portal.permission_system.scheme.repository import builtin_documents

    scheme = compile_scheme(builtin_documents()["default"])
    titles = {node_id: node.title for node_id, node in scheme.trees["R"].nodes.items()}
    for name, row in spec.items():
        written = row.requirement
        roles = set(re.findall(r"@[a-z_]+", written))
        if "免检" in written:
            roles.add("@free")
        slots = scheme.slots(name)
        assert slots and all(slot.classified for slot in slots), name
        assert {slot.a for slot in slots} == roles, (name, written)
        assert {titles[slot.resource] for slot in slots if slot.resource and slot.a != "@free"} == set(
            re.findall(r"“([^”]+)”", written)
        ), (name, written)


def test_declarations_are_complete_and_self_consistent():
    """ISA 指令声明字段齐全，参数不重名，流式指令只读且以 Watch 开头"""
    owners = {}
    for name, declaration in instruction_catalog().items():
        assert declaration.name == name
        assert declaration.owner in OWNER_MARKS, name
        assert declaration.description.strip(), name
        parameter_names = [parameter.name for parameter in declaration.parameters]
        assert len(parameter_names) == len(set(parameter_names)), name
        if declaration.target:
            assert declaration.target in parameter_names, (name, declaration.target)
        if declaration.streaming:
            assert not declaration.mutates and name.startswith("Watch"), name
        owners[declaration.owner] = owners.get(declaration.owner, 0) + 1
    assert set(owners) == set(OWNER_MARKS)


def test_every_owner_kernel_builds_with_a_handler_for_each_of_its_instructions():
    """每个 owner 的指令内核都能为其所有指令找到实现并成功构建

    A kernel refuses to start when an instruction it owns has no implementation."""

    from management_portal.hatg import kernel as kernel_module, routing

    kernel_module.reset_kernels_for_tests()
    try:
        for owner in ("lineage", "web", "resource", "execution"):
            assert routing.kernel_for(owner, required=True).owner == owner
    finally:
        kernel_module.reset_kernels_for_tests()


def test_the_society_service_rpc_contract_matches_its_domain_modules():
    """SocietyService 的 RPC 契约与各 domain 模块的处理函数一致

    SocietyService validates this at startup and refuses to run otherwise."""

    from management_portal.society_service import server

    server._validate_domain_handlers()
