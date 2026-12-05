"""Workbench and optional packaging operations at the same gates as their native pages."""
from management_common.feature_contributions import contribution


OBSERVED_OUTCOMES = frozenset({"InitializeNativeWorkbench", "SaveReleaseConfiguration", "StartReleaseRun"})


def workbench_entries(inv):
    if contribution("web.workbench_http") is None:
        raise FileNotFoundError("工作台接口不存在")
    from management_portal.workbench.service import get_service

    return get_service().catalog(inv.caller, inv.argument("lineage_id", ""))



def workbench(inv):
    if contribution("web.workbench_http") is None:
        raise FileNotFoundError("工作台接口不存在")
    from management_portal.workbench import http, studio

    # Preserve the installed Workbench HTTP command envelope budget.
    if inv.declaration.mutates:
        from management_common.canonical_json import canonical_json
        if len(canonical_json(inv.arguments).encode("utf-8")) > 524288:
            raise ValueError("工作台命令超过大小上限")
    actor = inv.caller
    app_id = inv.argument("workbench_id")
    name = inv.name
    panel = inv.argument("panel", "")
    if panel == "packaging" and not inv.declaration.mutates and not (name == "GetNativeWorkbench" and inv.argument("name") == "development"):
        http.packaging("workbench.packaging_context")
        http.packaging("workbench.packaging_state")
    if name == "GetNativeWorkbench":
        return http.native(inv.argument("name"), actor, panel=inv.argument("panel", ""))
    if name == "GetWorkbenchDefinition":
        return http.detail(app_id, actor, published=inv.argument("published", False), panel=inv.argument("panel", ""))
    if name == "GetWorkbenchActivationReport":
        return http.activation(app_id, actor)
    if name == "ListReleaseConfigurations":
        return http.packaging("workbench.packaging_dispatch")("configs.list", {}, actor)
    if name == "StartReleaseRun":
        return http.packaging("workbench.start_release_run")(inv.arguments, actor)
    if name == "SaveReleaseConfiguration":
        return http.packaging("workbench.save_release_configuration")(inv.arguments, actor)
    service = http.get_service()
    if name in {"GetWorkbenchPanelState", "SaveWorkbenchPanelState"}:
        panel = inv.argument("panel", "")
        values = (inv.argument("value"),) if name == "SaveWorkbenchPanelState" else ()
        if panel == "packaging":
            return http.packaging("workbench.packaging_state")(actor, app_id, *values)
        return service.store.state(app_id, actor, *values, panel=panel)
    if name in {"GetWorkbenchFacade", "ResolveWorkbenchObject", "ObserveWorkbenchReferences"}:
        from management_portal.workbench import semantics
        app = service.store.get(app_id, actor, published=not inv.argument("preview", False))
        if name == "GetWorkbenchFacade":
            return http.facade(service, app, panel=inv.argument("panel", ""), actor=actor)
        if name == "ResolveWorkbenchObject":
            return semantics.semantic_object(inv.argument("object"), actor)
        return semantics.observe(inv.argument("refs"), actor)
    if name == "BrowseWorkbenchDirectories":
        from management_portal.workbench.host_directories import browse
        service.store.get(app_id, actor)
        result = browse({key: value for key, value in inv.arguments.items() if key != "workbench_id"}, actor)
        service.store.get(app_id, actor)
        return result
    if name == "GetWorkbenchGeneration":
        return service.generation(inv.argument("job_id"), actor)
    if name == "InitializeNativeWorkbench":
        from management_portal.hatg.owner_outcomes import confirmed
        app = service.initialize(inv.argument("name"), actor)
        confirmed(name, {}, {"workbench_id": app["workbench_id"]})
        return app
    if name == "SetWorkbenchFavorite":
        return service.set_favorite(app_id, inv.argument("favorite"), actor)
    if name == "UpdateWorkbenchDefinition":
        return service.update(app_id, {**inv.argument("fields"), "expected_revision": inv.argument("expected_revision")}, actor)
    if name == "PublishWorkbenchRevision":
        return service.publish(app_id, actor, inv.argument("expected_revision"))
    if name == "DeleteWorkbenchDefinition":
        return service.delete(app_id, actor)
    if name == "GenerateWorkbench":
        return service.start_generation(inv.arguments, actor)
    if name == "StartWorkbenchReverse":
        return studio.start_reverse(service, {"id": app_id, "request_id": inv.argument("request_id"),
                                             "requirements": inv.argument("requirements", "")}, actor)
    if name == "ReviseWorkbenchPlan":
        return studio.revise_plan(service, inv.arguments, actor)
    if name == "ApplyWorkbenchPlan":
        return studio.apply_reverse(service, inv.arguments, actor)
    raise KeyError(name)


HANDLERS = dict.fromkeys((
    "GetNativeWorkbench", "GetWorkbenchDefinition", "GetWorkbenchGeneration", "GetWorkbenchActivationReport",
    "SetWorkbenchFavorite", "InitializeNativeWorkbench", "UpdateWorkbenchDefinition", "PublishWorkbenchRevision",
    "DeleteWorkbenchDefinition", "GenerateWorkbench", "StartWorkbenchReverse", "ReviseWorkbenchPlan", "ApplyWorkbenchPlan",
    "ListReleaseConfigurations", "SaveReleaseConfiguration", "StartReleaseRun", "GetWorkbenchFacade", "GetWorkbenchPanelState",
    "SaveWorkbenchPanelState", "ResolveWorkbenchObject", "ObserveWorkbenchReferences", "BrowseWorkbenchDirectories",
), workbench)

HANDLERS["ListWorkbenchEntries"] = workbench_entries


def replay_panel(inv, refs):
    from management_portal.workbench import http
    panel = inv.argument("panel", "")
    if panel == "packaging":
        return http.packaging("workbench.packaging_state")(inv.caller, inv.argument("workbench_id"))
    return http.get_service().store.state(inv.argument("workbench_id"), inv.caller, panel=panel)


def replay_definition(inv, refs):
    from management_portal.workbench import http
    return http.detail(inv.argument("workbench_id") or refs["workbench_id"], inv.caller)


def replay_job(inv, refs):
    from management_portal.workbench.service import get_service
    return get_service().generation(inv.argument("job_id") or refs["id"], inv.caller)


REPLAY_VIEWS = {
    "SaveWorkbenchPanelState": replay_panel,
    **dict.fromkeys(("UpdateWorkbenchDefinition", "PublishWorkbenchRevision", "InitializeNativeWorkbench"), replay_definition),
    **dict.fromkeys(("GenerateWorkbench", "StartWorkbenchReverse", "ReviseWorkbenchPlan", "ApplyWorkbenchPlan"), replay_job),
}
