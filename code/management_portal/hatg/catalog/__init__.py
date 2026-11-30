"""The HATG ISA instruction catalog: the declarations of all instruction categories.

The core categories are declared here; an installed feature adds its own
instructions and categories through ``isa.instructions``.
"""
from __future__ import annotations

from functools import lru_cache
from dataclasses import replace

from management_common.feature_contributions import contributions

from ..entry_ports import entry_ports
from ..lineage_versions import DEFINITION_MUTATIONS, VERSION_DESCRIPTION

from ..declarations import CATEGORIES, InstructionDeclaration, merge
from . import administration
from . import (
    blackboard, conversation, environment, family, family_internal, function_block, isa, lineage_definition,
    lineage_run, lineage_state, mailbox, organization, permission, resident, resident_execution,
    resource, directory, native_views, user, script_run, template,
)


def feature_instructions() -> tuple:
    """The ISA modules of the installed features: ``DECLARATIONS``, ``HANDLERS``, ``CATEGORIES``."""
    return tuple(module for _feature, module in contributions("isa.instructions"))


@lru_cache(maxsize=1)
def categories() -> dict[str, str]:
    """Category -> title: the core categories, then those the installed features add."""
    found = dict(CATEGORIES)
    for module in feature_instructions():
        for name, title in getattr(module, "CATEGORIES", {}).items():
            if found.setdefault(name, title) != title:
                raise RuntimeError(f"指令类别 {name} 有两个标题：{found[name]}、{title}")
    return found


@lru_cache(maxsize=1)
def _catalog() -> dict[str, InstructionDeclaration]:
    catalog = merge(
        resource.DECLARATIONS,
        directory.DECLARATIONS,
        native_views.DECLARATIONS,
        user.DECLARATIONS,
        resident.declarations(entry_ports().native_providers()),
        conversation.DECLARATIONS,
        mailbox.DECLARATIONS,
        resident_execution.DECLARATIONS,
        lineage_definition.DECLARATIONS,
        lineage_state.DECLARATIONS,
        blackboard.DECLARATIONS,
        lineage_run.DECLARATIONS,
        script_run.DECLARATIONS,
        function_block.DECLARATIONS,
        family.DECLARATIONS,
        family_internal.DECLARATIONS,
        template.DECLARATIONS,
        organization.DECLARATIONS,
        permission.DECLARATIONS,
        environment.DECLARATIONS,
        administration.DECLARATIONS,
        isa.DECLARATIONS,
        *(module.DECLARATIONS for module in feature_instructions()),
        *(module.DECLARATIONS for _, module in contributions("tools.declarations")),
    )
    names = categories()
    unknown = sorted(f"{name}（{item.category}）" for name, item in catalog.items() if item.surface == "instruction" and item.category not in names)
    if unknown:
        raise RuntimeError("指令使用未知类别：" + "、".join(unknown))
    listing = catalog["ListInstructions"]
    catalog["ListInstructions"] = replace(listing, parameters=tuple(
        replace(parameter, enum=tuple(names)) if parameter.name == "category" else parameter
        for parameter in listing.parameters
    ))
    return {name: replace(item, description=item.description + VERSION_DESCRIPTION)
            if name in DEFINITION_MUTATIONS else item for name, item in catalog.items()}


@lru_cache(maxsize=3)
def instruction_catalog(*, scope: str = "instruction") -> dict[str, InstructionDeclaration]:
    catalog = _catalog()
    if scope == "script":
        return catalog
    if scope not in {"instruction", "tool"}:
        raise ValueError(f"Invalid operation scope: {scope}")
    return {name: item for name, item in catalog.items() if item.surface == scope}


def declaration(name: str, *, scope: str = "instruction") -> InstructionDeclaration:
    from ..contracts import InstructionError

    item = instruction_catalog(scope=scope).get(name)
    if item is not None:
        return item
    other = _catalog().get(name)
    if other and other.surface == "tool":
        raise InstructionError("instruction.unknown", f"{name} 是工具 builtin:{other.tool} 的能力；请在“工具”分栏选择该工具。会话工具固定的后端需开启新会话后使用。")
    kind = {"instruction": "指令", "script": "脚本命令", "tool": "工具能力"}[scope]
    raise InstructionError("instruction.unknown", f"未登记的{kind}：{name}")
