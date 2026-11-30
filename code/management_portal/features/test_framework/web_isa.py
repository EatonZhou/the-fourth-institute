"""Test page reads use the same authenticated principal and domain as the HTTP routes."""
from management_common.principal.principal_core import actor_principal
from management_portal.web import page_api_auth

from .instructions import FILTERS

OWNER = "web"


def authorized_actor(inv):
    principal = actor_principal(inv.caller)
    try:
        return page_api_auth.authorize({
            "type": {"user": "user", "resident": "agent"}.get(principal.kind),
            "id": principal.id,
            "lineage_id": inv.argument("lineage_id"),
        })
    except PermissionError:
        raise
    except Exception as exc:
        from management_portal.hatg.contracts import InstructionError
        raise InstructionError("instruction.owner_unavailable", "Test API 身份校验暂不可用") from exc


def catalog_filters(inv):
    args = inv.arguments
    return {field.name: args[field.name] for field in FILTERS if field.name in args}


def catalog(inv):
    from . import api
    actor = authorized_actor(inv)
    projection = inv.argument("projection")
    if projection == "overview":
        result = api.query_overview(actor=actor)
    elif projection == "workspace":
        result = api.query_workspace(catalog_filters(inv), actor=actor)
    else:
        result = api.query_page(catalog_filters(inv), offset=inv.arguments.get("offset", 0),
                                limit=inv.arguments.get("limit", 100))
    return {"catalog": {**result, "access": page_api_auth.test_lab_access(actor)}}


def query_ids(inv):
    from . import api
    authorized_actor(inv)
    return api.query_case_ids(catalog_filters(inv))


def case(inv):
    from . import api
    authorized_actor(inv)
    return {"case": api.case_definition(inv.argument("case_id"))}


def source(inv):
    from . import api
    actor = authorized_actor(inv)
    try:
        value = api.implementation_source(inv.argument("case_id"), inv.argument("implementation_id"), actor=actor)
    except FileNotFoundError as exc:
        # A registered implementation whose source file is missing has invalid source data.
        raise ValueError(str(exc)) from exc
    return {"source": value}


def demo(inv):
    from . import live_adapter
    authorized_actor(inv)
    return live_adapter.demo_descriptor(inv.argument("case_id"))


HANDLERS = {
    "GetTestCatalog": catalog,
    "QueryTestCaseIds": query_ids,
    "GetTestCase": case,
    "GetTestCaseSource": source,
    "GetTestDemo": demo,
}
