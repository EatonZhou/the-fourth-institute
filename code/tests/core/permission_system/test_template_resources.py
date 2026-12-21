"""Template resources use SocietyService's recipe and the public read permissions.

:module: resource.service
"""
import json

from tests.support.isa_test_support import ok, run
from tests.support.lineage_lifecycle_test_support import lineage as lineage  # noqa: F401
from tests.support.lineage_lifecycle_test_support import future_creation_store as future_creation_store  # noqa: F401


def test_template_resource_reads_and_shared_permissions(lineage, monkeypatch):
    from tests.support.permission_test_support import enable
    from management_portal import permission_system

    recipe = ok("CreateTemplate", {"template": {
        "kind": "structure", "title": "Resource recipe", "body": {
            "roles": [{"key": "target", "from": "target"}], "components": [], "wires": [],
        },
    }})["template"]
    identifier = recipe["template_id"]
    permissions = enable(monkeypatch)
    permissions.users("reader", "refused")
    permissions.deny("refused", "@public", "@read")
    # Resource reads delegate to GetTemplate, which checks the public scope.
    assert not permission_system.allows("refused", "GetTemplate", {"template_id": identifier})
    for instruction, arguments in (("GetTemplate", {"template_id": identifier}),
                                    ("ResolveResource", {"address": identifier}),
                                    ("ReadResource", {"address": identifier})):
        assert permission_system.allows("reader", instruction, arguments)
        result = ok(instruction, arguments, actor="reader")
        if instruction == "ReadResource":
            assert json.loads(result["text"])["body"] == recipe["body"]
        if instruction == "ResolveResource":
            assert result["resource"]["title"] == "Resource recipe"
        denied = run(instruction, arguments, actor="refused")
        assert denied.status == "failed"
        assert denied.error["code"] == "instruction.not_found"
