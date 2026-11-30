"""Test page reads use the same authenticated principal and domain as the HTTP routes."""
from management_portal.web import page_api_auth

from .instructions import FILTERS
from .tool_auth import authorized_actor
from .run_web_isa import HANDLERS as RUN_HANDLERS, REPLAY_VIEWS

OWNER = "web"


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
    **RUN_HANDLERS,
    "GetTestCatalog": catalog,
    "QueryTestCaseIds": query_ids,
    "GetTestCase": case,
    "GetTestCaseSource": source,
    "GetTestDemo": demo,
}
