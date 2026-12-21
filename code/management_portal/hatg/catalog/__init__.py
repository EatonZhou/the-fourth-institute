"""The HATG ISA instruction catalog: the declarations of all instruction categories.

The core categories are declared here; an installed feature adds its own
instructions and categories through ``isa.instructions``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from types import MappingProxyType

from management_common.feature_contributions import contributions

from ..contracts import InstructionError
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


@dataclass(frozen=True, slots=True)
class _Catalog:
    categories: dict[str, str]
    scopes: dict[str, dict[str, InstructionDeclaration]]
    tools: frozenset[str]


@lru_cache(maxsize=1)
def _catalog() -> _Catalog:
    """Assemble every view from the same set of installed declarations."""
    features = feature_instructions()
    found = dict(CATEGORIES)
    for module in features:
        for name, title in getattr(module, "CATEGORIES", {}).items():
            if found.setdefault(name, title) != title:
                raise RuntimeError(f"指令类别 {name} 有两个标题：{found[name]}、{title}")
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
        *(module.DECLARATIONS for module in features),
        *(module.DECLARATIONS for _, module in contributions("tools.declarations")),
    )
    unknown = sorted(f"{name}（{item.category}）" for name, item in catalog.items()
                     if item.surface == "instruction" and item.category not in found)
    if unknown:
        raise RuntimeError("指令使用未知类别：" + "、".join(unknown))
    listing = catalog["ListInstructions"]
    catalog["ListInstructions"] = replace(listing, parameters=tuple(
        replace(parameter, enum=tuple(found)) if parameter.name == "category" else parameter
        for parameter in listing.parameters
    ))
    scopes = {"instruction": {}, "tool": {}, "script": catalog}
    for name, item in catalog.items():
        if name in DEFINITION_MUTATIONS:
            item = catalog[name] = replace(item, description=item.description + VERSION_DESCRIPTION)
        scopes[item.surface][name] = item
    return _Catalog(found, scopes, frozenset(item.tool for item in scopes["tool"].values()))


def categories() -> dict[str, str]:
    """Category -> title: the core categories, then those the installed features add."""
    return _catalog().categories.copy()


def _scope(scope: str) -> dict[str, InstructionDeclaration]:
    scopes = _catalog().scopes
    try:
        return scopes[scope]
    except KeyError:
        raise ValueError(f"Invalid operation scope: {scope}") from None


def instruction_catalog(*, scope: str = "instruction") -> dict[str, InstructionDeclaration]:
    """Give callers their own index. Only immutable declarations are shared."""
    return _scope(scope).copy()


# Existing installation hooks can invalidate either view. Always discard both.
categories.cache_clear = instruction_catalog.cache_clear = _catalog.cache_clear


def declared_tool_modules() -> frozenset[str]:
    return _catalog().tools


def operation_view() -> MappingProxyType[str, InstructionDeclaration]:
    """Read-only name lookup across both surfaces, without copying the whole index."""
    return MappingProxyType(_catalog().scopes["script"])


def declaration(name: str, *, scope: str = "instruction") -> InstructionDeclaration:
    item = _scope(scope).get(name)
    if item is not None:
        return item
    other = _catalog().scopes["script"].get(name)
    if other and other.surface == "tool":
        raise InstructionError("instruction.unknown", f"{name} 是工具 builtin:{other.tool} 的能力；请在“工具”分栏选择该工具。会话工具固定的后端需开启新会话后使用。")
    kind = {"instruction": "指令", "script": "脚本命令", "tool": "工具能力"}[scope]
    raise InstructionError("instruction.unknown", f"未登记的{kind}：{name}")
