"""Feature tool operations share the ordinary owner and permission contracts."""
from dataclasses import dataclass, field

from ..hatg.contracts import InstructionCall
from ..hatg.declarations import InstructionDeclaration


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolDeclaration(InstructionDeclaration):
    owner: str = "web"
    category: str = "tool"
    surface: str = field(default="tool", init=False)

    def __post_init__(self):
        InstructionDeclaration.__post_init__(self)
        InstructionCall(self.name)

    def schema(self):
        properties = {}
        for parameter in self.parameters:
            item = parameter.schema()
            item.pop("name", None)
            item.pop("required", None)
            if item.get("type") == "any":
                item.pop("type")
            if "max_length" in item:
                item["maxLength"] = item.pop("max_length")
            properties[parameter.name] = item
        inputs = {"type": "object", "properties": properties, "additionalProperties": False,
                  "required": [p.name for p in self.parameters if p.required]}
        return {"tool": self.tool, "surface": self.surface, "name": self.name, "description": self.description,
                "input_schema": inputs, "parameters": [p.schema() for p in self.parameters],
                "result": [p.schema() for p in self.result], "mutates": self.mutates,
                "target": self.target, "one_of": [list(g) for g in self.one_of], "any_of": list(self.any_of),
                "decides": [slot.to_dict() for slot in self.decides]}


def tool_declarations() -> dict[str, ToolDeclaration]:
    from ..hatg.catalog import instruction_catalog

    return instruction_catalog(scope="tool")


def permission_catalog():
    from ..hatg.catalog import instruction_catalog

    return instruction_catalog(scope="script")


def permission_declaration(name):
    from ..hatg.catalog import declaration

    return declaration(name, scope="script")
