"""Shared test fixtures for duties."""

from management_portal.society_service.graph import block_domain as function_block_domain
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.lineage_lifecycle_test_support import graph


def template(builtin_key):
    return next(item for item in ok("ListTemplates", {})["templates"] if item["builtin_key"] == builtin_key)


def apply(lineage_id, builtin_key, resident_id, **parameters):
    return ok("ApplyTemplate", {
        "lineage_id": lineage_id, "template_id": template(builtin_key)["template_id"],
        "target": {"kind": "resident", "resident_ids": [resident_id]}, "parameters": parameters,
    })["function_block_ids"][0]


def duties(lineage_id, holder_id):
    blocks = [b for b in graph(lineage_id)["function_blocks"] if (b.get("duty") or {}).get("holder_id") == holder_id]
    return sorted(blocks, key=lambda b: b["duty"]["position"])


def edit_duty(lineage_id, block_id, **changes):
    return run("ApplyLineageChanges", {
        "lineage_id": lineage_id, "operations": [], "function_block_id": block_id, "duty_changes": changes,
    }, version={lineage_id: graph(lineage_id)["revision"]})


def prompt_duty(lineage_id, holder_id, description, prompt, level="session"):
    return function_block_domain.functionalize(lineage_id, [], ACTOR, title=description, duty={
        "holder_id": holder_id, "description": description,
        "memory": {"prompt": prompt, "level": level},
    })


def preview_parts(resident_id):
    return {part["id"]: part for part in ok("GetPromptInjectionPreview", {"resident_id": resident_id})["parts"]}
