"""Test fixtures for committing named graph operations and reading their resulting objects."""

from management_portal.society_service.isa.definition import translate_changes
from management_portal.society_service.lineage.graph_edits import apply_lineage_changes


def change(lineage_id, actor, *operations, revision=None, creator=""):
    program, residents, refs = translate_changes(list(operations))
    result = apply_lineage_changes(
        lineage_id,
        {
            "program_operations": program,
            "resident_ids": residents,
            "expected_revision": revision,
        },
        actor,
        creator_resident_id=creator,
    )
    for operation in operations:
        kind = operation["kind"]
        identity = refs.get(operation.get("ref"), operation.get("id"))
        if identity and operation["op"] != "delete":
            result[kind] = next(
                item
                for item in result["lineage"]["program"][kind + "s"]
                if item["id"] == identity
            )
    return result


def create_component(lineage_id, value, actor):
    value = dict(value)
    revision = value.pop("expected_revision", None)
    creator = value.pop("created_by_principal_id", "")
    return change(
        lineage_id,
        actor,
        {"op": "create", "kind": "component", "value": value, "ref": "new"},
        revision=revision,
        creator=creator,
    )
