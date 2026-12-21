"""Instruction declarations: the only description an instruction has.

A declaration lists the instruction name, category, owning service, a
one-sentence description, parameters, result fields, whether it changes
state, whether it streams, which parameter names the target object, and the
decision slots: which objects a call is judged on (decision_898b8911a2ff
"指令声明与目录").  Each slot becomes one A element; a permission scheme
only says which A class node each element sits under and which R node a
fixed slot asks about (decision_b820faf42218 §3.2).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from .contracts import copy_payload, invalid


# The core categories; installed features add theirs (catalog.categories()).
CATEGORIES: dict[str, str] = {
    "resource": "资源",
    "user": "用户",
    "resident": "Resident",
    "conversation": "对话与上下文",
    "mailbox": "Mailbox",
    "resident_execution": "Resident 执行",
    "lineage_definition": "Lineage 定义",
    "lineage_state": "Lineage 共享状态",
    "blackboard": "黑板",
    "lineage_run": "Lineage 运行",
    "script_run": "脚本运行",
    "function_block": "Function Block",
    "family": "Family",
    "family_internal": "Family 内部机制",
    "template": "模板",
    "organization": "组织与分工",
    "permission": "权限",
    "environment": "运行环境",
    "isa": "指令集自描述",
}

# Owning services.  ``entry`` means the receiving entry answers locally.
OWNERS: dict[str, str] = {
    "resource": "ResourceService",
    "web": "Portal Web",
    "lineage": "SocietyService",
    "execution": "ExecutionService",
    "entry": "入口本地",
}
# Owner marks embedded in instruction IDs so GetInstructionExecution can route.
OWNER_MARKS: dict[str, str] = {
    "resource": "res",
    "web": "web",
    "lineage": "lin",
    "execution": "exe",
    "entry": "ent",
}
PARAM_TYPES = frozenset({"string", "integer", "number", "boolean", "object", "array", "any"})


def _matches(value: Any, value_type: str) -> bool:
    if value_type == "any":
        return True
    if value_type == "string":
        return isinstance(value, str)
    if value_type == "boolean":
        return isinstance(value, bool)
    if value_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if value_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if value_type == "object":
        return isinstance(value, Mapping)
    if value_type == "array":
        return isinstance(value, list)
    return False


class _SchemaFields(Mapping):
    """A declaration owns its nested schema. Readers get detached JSON."""

    def __init__(self, fields: Mapping[str, Any]):
        self._fields = copy_payload(dict(fields))

    def __len__(self):
        return len(self._fields)

    def __iter__(self):
        return iter(self._fields)

    def __getitem__(self, name):
        return copy_payload(self._fields[name])

    def copy(self):
        return copy_payload(self._fields)


@dataclass(frozen=True, slots=True)
class Param:
    """One parameter or result field."""

    name: str
    type: str = "string"
    required: bool = False
    description: str = ""
    enum: tuple[Any, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    properties: Mapping[str, Mapping[str, Any]] | None = None
    items: Mapping[str, Any] | None = None
    allow_empty: bool = False
    # A result field kept whole in the execution record: a replayed call
    # returns it (object IDs and state flags are always kept).
    replay: bool = False
    _schema: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.type not in PARAM_TYPES:
            raise RuntimeError(f"未知参数类型 {self.type}（{self.name}）")

        if self.enum:
            object.__setattr__(self, "enum", tuple(self.enum))
        if self.properties is not None:
            object.__setattr__(self, "properties", _SchemaFields(self.properties))
        if self.items is not None:
            object.__setattr__(self, "items", _SchemaFields(self.items))
        payload: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "required": self.required,
            "description": self.description,
        }
        if self.enum:
            payload["enum"] = self.enum
        if self.minimum is not None:
            payload["minimum"] = self.minimum
        if self.maximum is not None:
            payload["maximum"] = self.maximum
        if self.max_length is not None:
            payload["max_length"] = self.max_length
        object.__setattr__(self, "_schema", payload)

    def schema(self) -> dict[str, Any]:
        payload = self._schema.copy()
        if self.enum:
            payload["enum"] = copy_payload(list(self.enum))
        if self.properties is not None:
            payload["properties"] = self.properties.copy()
        if self.items is not None:
            payload["items"] = self.items.copy()
        return payload

    def check(self, value: Any) -> str:
        """Return an error description, or an empty string when valid."""

        if value is None:
            # JSON null is a value for an any-typed parameter (for example "unset" in a compare-and-set).
            return "" if not self.required or self.type == "any" else "缺少值"
        if not _matches(value, self.type):
            return f"应为 {self.type}"
        if self.enum and value not in self.enum:
            return "取值应为 " + " | ".join(str(item) for item in self.enum)
        if self.type in {"integer", "number"}:
            if self.minimum is not None and value < self.minimum:
                return f"不能小于 {self.minimum}"
            if self.maximum is not None and value > self.maximum:
                return f"不能大于 {self.maximum}"
        if self.max_length is not None and isinstance(value, (str, list)) and len(value) > self.max_length:
            return f"长度不能超过 {self.max_length}"
        return ""


@dataclass(frozen=True, slots=True)
class DecisionSlot:
    """One object a call is judged on; every permission scheme shares it (decision_b820faf42218 §3.2).

    An argument slot judges the objects ``argument`` (a parameter path) names,
    one request each; ``types`` limits them to these resource types.  An
    ``optional`` slot asks nothing when the argument is not given.  With
    ``via`` (``<record>.<field>``) the argument names saved records and the
    object judged is what each record names in that field; with ``place``
    (related type -> parameter paths) the argument is the type of an object
    about to be created and the object judged is the R node it will sit under.
    A sole ``$caller`` path uses the authenticated creator's Resident or User
    personal space; it never reads a field from the request body.

    A fixed slot (``fixed``) names no object: the scheme says which R node it
    asks about.  Its name only tells the slots of one instruction apart.
    """

    argument: str = ""
    types: tuple[str, ...] = ()
    optional: bool = False
    via: str = ""
    place: tuple[tuple[str, tuple[str, ...]], ...] = ()
    fixed: str = ""
    # When the named optional object is absent, use this fixed decision instead.
    fallback_for: str = ""

    def to_dict(self) -> dict[str, Any]:
        if not self.argument:
            return {"fixed": self.fixed, **({"fallback_for": self.fallback_for} if self.fallback_for else {})}
        value: dict[str, Any] = {"argument": self.argument}
        if self.via:
            value["via"] = self.via
        if self.place:
            value["place"] = {related: list(paths) for related, paths in self.place}
        if self.types:
            value["types"] = list(self.types)
        if self.optional:
            value["optional"] = True
        return value


def On(argument: str, *types: str, optional: bool = False, via: str = "",
       place: Mapping[str, tuple[str, ...]] | None = None) -> DecisionSlot:
    """An argument slot: the objects ``argument`` names, of ``types`` when given."""

    return DecisionSlot(argument=argument, types=types, optional=optional, via=via,
                        place=tuple((related, tuple(paths)) for related, paths in (place or {}).items()))


def Fixed(name: str = "fixed", *, fallback_for: str = "") -> DecisionSlot:
    """A fixed slot: the scheme names the R node it asks about."""

    return DecisionSlot(fixed=name, fallback_for=fallback_for)


def decision_elements(name: str, decides: tuple[DecisionSlot, ...]) -> tuple[tuple[str, DecisionSlot], ...]:
    """``(A element, slot)`` per decision slot: one slot takes the instruction's name, several ``<name>:<argument or fixed name>``."""
    if len(decides) == 1:
        return ((name, decides[0]),)
    return tuple((f"{name}:{slot.argument or slot.fixed}", slot) for slot in decides)


# The slots of an instruction judged on no particular object.
FIXED = (Fixed(),)
# The slots of an instruction judged on the Lineage, Resident or User its ``<type>_id`` names.
ON_LINEAGE = (On("lineage_id", "lineage"),)
ON_RESIDENT = (On("resident_id", "resident"),)
ON_USER = (On("user_id", "user"),)


def P(name: str, type: str = "string", description: str = "", **options: Any) -> Param:
    """Optional parameter."""

    return Param(name=name, type=type, description=description, **options)


def R(name: str, type: str = "string", description: str = "", **options: Any) -> Param:
    """Required parameter."""

    return Param(name=name, type=type, required=True, description=description, **options)


# Paging (decision_898b8911a2ff "声明格式"): a call reads one page of ``limit`` items; ``cursor``
# hands back the previous page's ``next_cursor`` unchanged; a missing or empty ``next_cursor``
# means no page follows.
def CURSOR(description: str = "上一页结果的 next_cursor，原样交回；不填时读第一页", *, required: bool = False) -> Param:
    return Param(name="cursor", required=required, description=description)


def NEXT_CURSOR(description: str = "还有下一页时返回，作为下一次调用的 cursor；不返回或为空表示已读完") -> Param:
    return Param(name="next_cursor", description=description)


def cursor_offset(value: Any) -> int:
    """The position a ``cursor`` stands for, for a list paged by position (``offset_cursor`` wrote it)."""
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isascii() and text.isdigit():
        try:
            return int(text)
        except ValueError:  # The decimal string exceeded the interpreter's conversion limit.
            pass
    raise invalid("cursor 无效：请原样交回上一页的 next_cursor")


def page_arguments(arguments: Mapping[str, Any], *, token=False) -> dict[str, Any]:
    """Translate canonical paging controls to the native page owner's existing contract."""
    values = {key: value for key, value in arguments.items() if value is not None}
    for canonical, legacy in (("cursor", "page_token" if token else "offset"),
                              ("limit", "page_size" if token else "limit")):
        if canonical == legacy or canonical not in values:
            continue
        value = values.pop(canonical)
        if legacy == "offset":
            value = cursor_offset(value)
        if legacy in values and values[legacy] != value:
            raise invalid(f"{canonical} 与 {legacy} 的分页位置或大小不一致")
        values[legacy] = value
    return values


def offset_cursor(offset: Any) -> str:
    """The ``next_cursor`` of a list paged by position: empty when no page follows (``offset`` is None)."""
    return "" if offset is None else str(int(offset))


DISCOVERY_GROUPS = {
    "general": "通用",
    "application": "应用",
    "internal": "内部维护",
    "operations": "运维",
}


@dataclass(frozen=True, slots=True)
class InstructionDeclaration:
    name: str
    category: str
    owner: str
    description: str
    parameters: tuple[Param, ...] = ()
    result: tuple[Param, ...] = ()
    mutates: bool = False
    streaming: bool = False
    target: str = ""
    # Alternative required parameter groups: exactly one group must be present.
    one_of: tuple[tuple[str, ...], ...] = ()
    # Filter parameters of which at least one must be present; each given one is decided on its own.
    any_of: tuple[str, ...] = ()
    # (argument, owner) pairs: a call carrying that argument runs at that service instead of
    # ``owner``. One instruction can then cover state held by two services (ClearMailbox).
    argument_owners: tuple[tuple[str, str], ...] = ()
    # The objects a call is judged on; one A element each (decision_b820faf42218 §3.2).
    decides: tuple[DecisionSlot, ...] = ()
    # Discovery is independent of object category, routing and authorization.
    discovery_group: str = "general"
    surface: str = "instruction"
    tool: str = ""
    page_access: str = ""  # Admission required by a native page owner.
    # Derived once: validation, fingerprints and permission requests read these on every call.
    _parameter_map: dict = field(init=False, repr=False, compare=False, default_factory=dict)
    _required_parameters: tuple[Param, ...] = field(init=False, repr=False, compare=False)
    _replay_fields: tuple = field(init=False, repr=False, compare=False, default=())
    _elements: tuple = field(init=False, repr=False, compare=False, default=())

    @property
    def elements(self) -> tuple[tuple[str, DecisionSlot], ...]:
        return self._elements

    def __post_init__(self) -> None:
        if self.page_access not in {"", "principal", "session"}:
            raise ValueError(f"Unknown page access requirement: {self.page_access}")
        names = {param.name: param for param in self.parameters}
        object.__setattr__(self, "_parameter_map", names)
        object.__setattr__(self, "_required_parameters", tuple(p for p in self.parameters if p.required))
        object.__setattr__(self, "_replay_fields", tuple(param.name for param in self.result if param.replay))
        object.__setattr__(self, "_elements", decision_elements(self.name, self.decides))
        if self.surface not in {"instruction", "tool"} or bool(self.tool) != (self.surface == "tool"):
            raise ValueError(f"{self.name} 的 surface 与 tool 不一致")
        if self.surface == "tool" and (not re.fullmatch(r"[A-Za-z0-9_]{1,20}", self.tool) or self.owner == "entry"):
            raise ValueError(f"{self.name} 的工具模块或拥有服务无效")
        if self.discovery_group not in DISCOVERY_GROUPS:
            raise RuntimeError(f"{self.name} 使用未知发现分组 {self.discovery_group}")
        # The category is checked when the catalog is built: a feature's
        # declarations may use a category the feature itself adds.
        if self.owner not in OWNERS:
            raise RuntimeError(f"{self.name} 使用未知拥有服务 {self.owner}")
        if len(names) != len(self.parameters):
            raise RuntimeError(f"{self.name} 声明了重复参数")
        if self.streaming and self.mutates:
            raise RuntimeError(f"{self.name} 流式指令必须是只读指令")
        elements = [element for element, _slot in self.elements]
        if len(elements) != len(set(elements)):
            raise RuntimeError(f"{self.name} 的判定槽重名：每个槽的参数或固定名必须不同")
        target_root = self.target.split(".")[0]
        if target_root and target_root not in names:
            raise RuntimeError(f"{self.name} 的目标参数 {self.target} 未声明")
        for group in self.one_of:
            for name in group:
                if name not in names:
                    raise RuntimeError(f"{self.name} 的参数组引用了未声明参数 {name}")
        for name in self.any_of:
            if name not in names:
                raise RuntimeError(f"{self.name} 的参数组引用了未声明参数 {name}")
        for name, owner in self.argument_owners:
            if name not in names:
                raise RuntimeError(f"{self.name} 按未声明参数 {name} 分流")
            if owner not in OWNERS or owner == self.owner:
                raise RuntimeError(f"{self.name} 按参数分流到无效服务 {owner}")
        if self.argument_owners and self.streaming:
            raise RuntimeError(f"{self.name} 流式指令不按参数分流")
        for slot in self.decides:
            if bool(slot.argument) == bool(slot.fixed):
                raise RuntimeError(f"{self.name} 的判定槽要么指向参数，要么是固定槽")
            if slot.fallback_for and (not slot.fixed or not any(
                other.argument == slot.fallback_for and other.optional and not other.via and not other.place
                for other in self.decides
            )):
                raise RuntimeError(f"{self.name} 的后备固定槽需要对应的可选对象参数")
            if slot.argument and slot.argument.split(".")[0] not in names:
                raise RuntimeError(f"{self.name} 的判定槽引用了未声明参数 {slot.argument}")
            if (slot.via or slot.place) and (slot.types or (slot.via and slot.place)):
                raise RuntimeError(f"{self.name} 的判定槽 {slot.argument}：via、place、types 互斥")
            for _related, paths in slot.place:
                if "$caller" in paths and (paths != ("$caller",) or _related not in {"resident", "personal_space"}):
                    raise RuntimeError(f"{self.name} 的 $caller 落点必须单独用于 resident 或 personal_space")
                for path in paths:
                    if path != "$caller" and path.split(".")[0] not in names:
                        raise RuntimeError(f"{self.name} 的落点参数 {path} 未声明")

    @property
    def parameter_map(self) -> dict[str, Param]:
        return self._parameter_map.copy()

    @property
    def replay_fields(self) -> tuple[str, ...]:
        """Result fields a replayed call returns as first reported."""
        return self._replay_fields

    @property
    def owners(self) -> tuple[str, ...]:
        """Every service that runs some calls of this instruction."""
        return (self.owner, *(owner for _name, owner in self.argument_owners))

    def owner_for(self, arguments: Mapping[str, Any]) -> str:
        """The service that runs a call with these arguments."""
        for name, owner in self.argument_owners:
            if arguments.get(name) not in (None, ""):
                return owner
        return self.owner

    def validate_arguments(self, arguments: Mapping[str, Any]) -> None:
        declared = self._parameter_map
        unknown = [name for name in arguments if name not in declared]
        if unknown:
            unknown.sort()
            raise invalid(
                f"{self.name} 不接受参数：" + "、".join(unknown), unknown_arguments=unknown
            )
        missing = []
        for param in self._required_parameters:
            value = arguments.get(param.name)
            if value is None:
                if param.type != "any" or param.name not in arguments:
                    missing.append(param.name)
            elif param.type == "string" and value == "" and not param.allow_empty:
                missing.append(param.name)
        if missing:
            raise invalid(f"{self.name} 缺少参数：" + "、".join(missing), missing_arguments=missing)
        problems = []
        for name, value in arguments.items():
            reason = declared[name].check(value)
            if reason:
                problems.append({"argument": name, "reason": reason})
        if problems:
            raise invalid(
                f"{self.name} 参数无效："
                + "；".join(f"{item['argument']} {item['reason']}" for item in problems),
                invalid_arguments=problems,
            )
        if self.one_of:
            present = [
                group
                for group in self.one_of
                if all(arguments.get(name) is not False and arguments.get(name) not in (None, "", [], {}) for name in group)
            ]
            if len(present) != 1:
                rendered = " 或 ".join("+".join(group) for group in self.one_of)
                raise invalid(
                    f"{self.name} 需要且只能提供一组参数：{rendered}",
                    alternatives=[list(group) for group in self.one_of],
                )
        if self.any_of and all(arguments.get(name) in (None, "", [], {}) for name in self.any_of):
            raise invalid(
                f"{self.name} 至少需要一个参数：" + "、".join(self.any_of),
                alternatives=[[name] for name in self.any_of],
            )

    def summary(self) -> dict[str, Any]:
        if self.surface == "tool":
            title = "工具"
        elif self.category in CATEGORIES:
            title = CATEGORIES[self.category]
        else:
            from .catalog import categories

            title = categories()[self.category]

        return {
            "instruction": self.name,
            "category": self.category,
            "category_title": title,
            "surface": self.surface,
            **({"tool": self.tool} if self.tool else {}),
            "discovery_group": self.discovery_group,
            "owner": self.owner,
            "owner_title": OWNERS[self.owner],
            "description": self.description,
            "mutates": self.mutates,
            "streaming": self.streaming,
        }

    def schema(self) -> dict[str, Any]:
        payload = self.summary()
        payload["parameters"] = [param.schema() for param in self.parameters]
        payload["result"] = [param.schema() for param in self.result]
        payload["target"] = self.target
        if self.page_access:
            payload["page_access"] = self.page_access
        if self.one_of:
            payload["one_of"] = [list(group) for group in self.one_of]
        if self.any_of:
            payload["any_of"] = list(self.any_of)
        if self.argument_owners:
            payload["argument_owners"] = [{"argument": name, "owner": owner} for name, owner in self.argument_owners]
        return payload


def target_value(declaration: InstructionDeclaration, arguments: Mapping[str, Any]) -> str:
    """The ID of the object a call targets, anchored on the root of an address
    such as ``workspace_x/report.md``; "" when the call names none."""

    if not declaration.target:
        return ""
    value: Any = arguments
    for part in declaration.target.split("."):
        if not isinstance(value, Mapping):
            return ""
        value = value.get(part)
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "").strip().split("/", 1)[0]


PLACEMENT = (
    P("near_resident_id", description="在该 Resident 附近寻找空位；只影响画布位置"),
    P("placement", "object", "节点尺寸信息（node_sizes、child_size），单位为画布坐标"),
    P("x", "number", "首选横坐标，被占用时就近避让"),
    P("y", "number", "首选纵坐标，被占用时就近避让"),
)


def merge(*groups: tuple[InstructionDeclaration, ...]) -> dict[str, InstructionDeclaration]:
    catalog: dict[str, InstructionDeclaration] = {}
    for group in groups:
        for declaration in group:
            if declaration.name in catalog:
                raise RuntimeError(f"指令 {declaration.name} 被声明了两次")
            catalog[declaration.name] = declaration
    return catalog


def page_view(name, description, parameters, result, *, owner="web", category="user", write=False, session=False, target=""):
    return InstructionDeclaration(name=name, owner=owner, category=category, description=description,
                                  parameters=parameters, result=result, decides=FIXED, mutates=write, target=target,
                                  page_access="session" if session else "principal", discovery_group="application")
