"""Feature tool operations share the ordinary owner and permission contracts."""
from dataclasses import dataclass, field

from ..hatg.contracts import InstructionCall, copy_payload
from ..hatg.declarations import InstructionDeclaration


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolDeclaration(InstructionDeclaration):
    owner: str = "web"
    category: str = "tool"
    surface: str = field(default="tool", init=False)
    _input_properties: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        InstructionDeclaration.__post_init__(self)
        InstructionCall(self.name)

        # The input schema uses JSON Schema spelling and omits ISA-only fields.
        # Project it once. Never share its mutable values with the ISA fields.
        properties = []
        for parameter in self.parameters:
            item = parameter.schema()
            item.pop("name", None)
            item.pop("required", None)
            if item.get("type") == "any":
                item.pop("type")
            if "max_length" in item:
                item["maxLength"] = item.pop("max_length")
            nested = bool(parameter.enum) or parameter.properties is not None or parameter.items is not None
            properties.append((parameter.name, item, nested))
        object.__setattr__(self, "_input_properties", tuple(properties))

    def schema(self):
        properties = {name: copy_payload(item) if nested else item.copy()
                      for name, item, nested in self._input_properties}
        inputs = {"type": "object", "properties": properties, "additionalProperties": False,
                  "required": [p.name for p in self._required_parameters]}
        return {"tool": self.tool, "surface": self.surface, "name": self.name, "description": self.description,
                "input_schema": inputs, "parameters": [p.schema() for p in self.parameters],
                "result": [p.schema() for p in self.result], "mutates": self.mutates,
                "target": self.target, "one_of": [list(g) for g in self.one_of], "any_of": list(self.any_of),
                "decides": [slot.to_dict() for slot in self.decides]}


def tool_declarations() -> dict[str, ToolDeclaration]:
    from ..hatg.catalog import instruction_catalog

    return instruction_catalog(scope="tool")


def permission_catalog():
    from ..hatg.catalog import operation_view

    return operation_view()


def permission_declaration(name):
    from ..hatg.catalog import declaration

    return declaration(name, scope="script")
