"""Exercise the WALL Tool at its real Web owner with an isolated execution store.

:module: workflow.wall
:importance: P2
"""
import uuid

import pytest
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.wall_resident_cleanup_test_support import allocation  # noqa: F401
from tests.support.wall_test_support import wall_project  # noqa: F401

from management_common.portal.database import portal_database
from management_portal.features.wall import backend, tool_handlers, tools
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding
from management_portal.hatg.store import ExecutionStore


@pytest.fixture
def run(wall_project):
    catalog = {d.name: d for d in tools.DECLARATIONS}
    store = ExecutionStore(portal_database(schema="wall_tool_" + uuid.uuid4().hex[:8]))
    store.install()
    binding = OwnerBinding(owner="web", handlers=tool_handlers.HANDLERS)

    def authorize(declaration, args, context):
        if context.caller == "denied":
            raise PermissionError("denied by scheme")

    kernel = InstructionKernel(binding, catalog=catalog, store=store, authorize=authorize)

    def execute(name, arguments, *, actor="owner", key=""):
        return kernel.execute(InstructionCall(name, arguments, idempotency_key=key),
                              InstructionContext(actor, "web"))
    return execute


def test_wall_tool_discovery_and_read_boundary(run, wall_project):
    installed = instruction_catalog(scope="tool")
    names = set(tool_handlers.HANDLERS)
    assert names == {name for name, d in installed.items() if d.tool == "wall"}
    assert names.isdisjoint(instruction_catalog())
    args = {"project": "portal", "source": "plan.md"}
    raw = backend.source_document(args["project"], args["source"], "owner")
    assert run("GetWallSource", args).result == raw
    assert run("GetWallSource", args, actor="denied").error["code"] == "instruction.forbidden"
    assert run("GetWallSource", args, actor="outsider").error["code"] == "instruction.forbidden"
    assert run("GetWallSource", args, actor="resident_123456789abc").error["code"] == "instruction.forbidden"
    assert run("GetWallSource", {**args, "actor": "owner"}).error["code"] == "instruction.invalid_arguments"
    assert run("GetWallSource", {**args, "source": "unlisted.md"}).error["code"] == "instruction.not_found"


def test_stop_without_a_target_leaves_project_jobs_running(run):
    """工程级任务的空卡片地址不能把无目标的停止请求扩大为批量取消。"""
    for action in ("verify", "publish-all"):
        backend.action({"action": action}, "owner")
    for target in ({}, {"block": "", "job_id": ""}, {"block": " "}):
        result = run("ApplyWallAction", {"project": "portal", "action": "stop", **target}, key=uuid.uuid4().hex)
        jobs = backend._read_state()["jobs"]
        assert len(jobs) == 2 and not any(job["cancel_requested"] for job in jobs.values())
        assert result.error["code"] == "instruction.invalid_arguments"
    card = backend.action({"action": "implement", "block": "plan.md#plan"}, "owner")["job"]
    stopped = run("ApplyWallAction", {"project": "portal", "action": "stop", "block": card["block"]}, key="card")
    assert stopped.status == "committed", stopped.error
    jobs = backend._read_state()["jobs"]
    assert [key for key, job in jobs.items() if job["cancel_requested"]] == [card["id"]]


@pytest.mark.parametrize("selection", [[], ["  "], None, [None]])
def test_empty_verify_selection_never_queues_a_full_regression(wall_project, selection):
    """指定测试范围时无有效用例即拒绝入队。"""
    with pytest.raises(ValueError, match="测试用例"):
        backend.action({"action": "verify", "test_case_ids": selection}, "owner")
    assert not backend._read_state()["jobs"]


def test_wall_pending_unregister_preserves_recovery_receipt(run, monkeypatch):
    from management_common.operation.errors import OperationError

    def pending(args, actor):
        raise OperationError("pending", code="wall.unregister_pending", http_status=503,
                             retryable=True, commit_state="unknown", details={"cleanup": "pending"})

    monkeypatch.setattr(backend, "unregister", pending)
    error = run("UnregisterWallProject", {"project": "fixture"}, key="unregister").error
    assert error["code"] == "instruction.owner_unavailable"
    assert error["details"]["reason"] == "wall.unregister_pending"
    assert error["retryable"]
    assert error["details"]["cleanup"] == "pending"
    assert error["commit_state"] == "unknown"


def test_wall_discussion_preserves_committed_projection_error(run, monkeypatch):
    from management_common.operation.errors import OperationError

    details = {"domain_committed": True, "recovery": "projection_only",
               "resident_creation": {"request_id": "invocation-create:fixture", "lineage_id": "lineage_111111111111"}}

    def pending(args, actor):
        raise OperationError("projection pending", code="projection.pending", http_status=503,
                             commit_state="committed", details=details)

    monkeypatch.setattr(backend, "action", pending)
    error = run("ApplyWallAction", {"project": "portal", "action": "discuss"}, key="discuss").error
    assert error["code"] == "instruction.projection_pending"
    assert error["commit_state"] == "committed" and not error["retryable"]
    assert error["details"] == {**details, "reason": "projection.pending"}


def test_wall_tool_review_and_action_replay(run, wall_project, monkeypatch):
    args = {"project": "portal", "block": "plan.md#plan"}
    point = run("GetWallBlock", args).result["block"]
    args = {**args, "read_revision": point["read_revision"], "reviewed": True}
    receipt = run("SetWallBlockReviewed", args, key="review-a")
    assert receipt.status == "committed", receipt.error
    assert run("SetWallBlockReviewed", args, key="review-a").result == receipt.result
    assert run("GetWallBlock", {"project": "portal", "block": args["block"]}, actor="viewer").result["block"]["reviewed"] is False
    stale = run("SetWallBlockReviewed", {**args, "read_revision": "outdated"}, key="review-b")
    assert stale.error["code"] == "instruction.invalid_arguments"
    action = {"project": "portal", "action": "analyse"}
    first = run("ApplyWallAction", action, key="one-click")
    assert first.status == "committed", first.error
    replay = run("ApplyWallAction", action, key="one-click")
    assert replay.replayed and first.result["job"]["id"] == replay.result["job"]["id"]
    assert list(backend._read_state()["jobs"]) == [replay.result["job"]["id"]]


def test_wall_page_tool_route(request, registered_portal_tools, monkeypatch):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.web import asgi

    wall_project = request.getfixturevalue("wall_project")
    path = "/api/tools/execute"
    body = {"tool": "builtin:wall", "operation": "GetWallSource",
            "arguments": {"project": "portal", "source": "plan.md"}}
    from tests.support.security_http_support import session_headers, session_resolver
    app = Starlette(routes=[Route(path, asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = session_resolver("owner")
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post(path, json=body).status_code == 401
        client.headers.update(session_headers())
        assert client.post(path, json=body, headers={"Origin": "https://other.invalid"}).status_code == 403
        client.headers.update({"Origin": "http://localhost"})
        result = client.post(path, json=body)
        assert result.status_code == 200, result.text
        assert result.json()["result"]["content"] == (wall_project / "plan.md").read_text()
        write = {"tool": "builtin:wall", "operation": "ApplyWallAction", "idempotency_key": "public-click",
                 "arguments": {"project": "portal", "action": "analyse"}}
        first = client.post(path, json=write)
        assert first.status_code == 200, first.text
        second = client.post(path, json=write)
        assert second.json()["replayed"] is True
        assert list(backend._read_state()["jobs"]) == [second.json()["result"]["job"]["id"]]
        assert second.json()["result"]["job"] == backend._read_state()["jobs"][second.json()["result"]["job"]["id"]]
        # The authenticated retry still has a receipt after its project disappears.
        record = backend.project("portal", "owner")
        backend._change(lambda data: data["projects"].update({"removable": {**record, "id": "removable"}}))
        unregister = {"tool": "builtin:wall", "operation": "UnregisterWallProject",
                      "arguments": {"project": "removable"}, "idempotency_key": "remove-once"}
        removed = client.post(path, json=unregister)
        assert removed.status_code == 200, removed.text
        assert removed.json()["result"] == {"removed": True}
        repeated = client.post(path, json=unregister)
        assert repeated.json()["replayed"] and repeated.json()["result"] == {"removed": True}
        assert (wall_project / "SPEC.md").exists()
        from types import SimpleNamespace
        monkeypatch.setattr(backend, "get_portal_access_store", lambda: SimpleNamespace(is_active=lambda _: False))
        assert client.post(path, json=write).status_code == 403
        assert list(backend._read_state()["jobs"]) == [second.json()["result"]["job"]["id"]]


def test_wall_tool_orphan_recovery_replay(run, permissions, wall_project):
    """The explicit parent reaches the owner, and an authenticated retry returns one removal."""
    from management_portal.features.wall import store

    key, parent = "legacy-wall", "absent-project"
    permissions.administrator("owner")
    permissions.users("viewer", category="intern")
    record = {"id": key, "project_id": parent, "root": str(wall_project), "title": "legacy"}
    backend._change(lambda state: state["projects"].update({key: record}))
    args = {"project": key, "orphaned_project_id": parent}
    permission = instruction_catalog(scope="tool")["UnregisterWallProject"]
    from management_portal import permission_system
    permission_system.authorize_instruction(permission, args, InstructionContext("owner", "web"))
    refusal = run("UnregisterWallProject", args, actor="viewer", key="denied-orphan")
    assert refusal.error["code"] == "instruction.forbidden"
    assert run("UnregisterWallProject", args, key="one-orphan").result == {"removed": True}
    assert run("UnregisterWallProject", args, key="one-orphan").replayed
    with store.database().read() as db:
        from management_common.state import deletions
        removed = deletions.get(db, "wall", key)
    assert (removed["deleted_by"], removed["project_id"]) == ("owner", parent)
    assert (wall_project / "SPEC.md").is_file()


def test_wall_search_filters_before_observing_and_checks_project(run, monkeypatch):
    from management_portal import permission_system
    from management_portal.resources import semantic_search_jobs as jobs

    records = [
        {"search_id": key, "surface": "wall", "project": project, "updated_at": index,
         "created_by": "colleague", "status": "running"}
        for index, (key, project) in enumerate([("visible", "portal"), ("private", "portal"), ("elsewhere", "other")])
    ]
    store = jobs.surface("wall").store
    monkeypatch.setattr(type(store), "load", lambda _: records)
    monkeypatch.setattr(type(store), "get", lambda _, key: next(row for row in records if row["search_id"] == key))
    reads = []
    monkeypatch.setattr(permission_system, "allows_roles", lambda actor, roles: actor == "owner" and roles == [("@read", "visible")])
    monkeypatch.setattr(jobs, "get_search", lambda surface, key, actor: reads.append((surface, key, actor)) or {"search_id": key})
    assert run("ListWallSearches", {"project": "portal"}).result == {"searches": [{"search_id": "visible"}]}
    assert reads == [("wall", "visible", "owner")]
    wrong = run("RefreshWallSearch", {"project": "portal", "search_id": "elsewhere"}, key="refresh")
    assert wrong.error["code"] == "instruction.not_found"


def test_wall_tool_test_case_reads_current_binding(run, monkeypatch):
    from management_portal.features.test_framework import api
    monkeypatch.setattr(api, "case_definition", lambda key: {"design_point_ref": None})
    assert run("GetWallTestBinding", {"case_id": "case1"}).result == {
        "case_id": "case1", "status": "unbound", "ref": None,
    }
    monkeypatch.setattr(api, "case_definition", lambda key: {"design_point_ref": "ref1"})
    observed = []
    monkeypatch.setattr(backend, "resolve_design_point", lambda ref, actor:
                        observed.append((ref, actor)) or {"status": "valid", "ref": ref, "url": "/wall?project=p"})
    assert run("GetWallTestBinding", {"case_id": "case1"}, actor="viewer").result["url"] == "/wall?project=p"
    assert observed == [("ref1", "viewer")]


def test_wall_search_uses_current_par_resource_and_project_slots(permissions):
    from management_portal import permission_system

    actor = "wall_reader"
    project, search = "WallProject", "search_123456789abc"
    permissions.users(actor, category="intern")
    permissions.place(Fact("project", project), Fact("search", search, {"project": project}))
    context = InstructionContext(actor, "web")
    catalog = instruction_catalog(scope="tool")
    search_args = {"project": "wall-local-key", "search_id": search}
    assert permission_system.allows(actor, "RegisterWallProject", {"project_id": project}) == permission_system.allows(
        actor, "UpdateProject", {"project_id": project})
    permissions.grant(actor, search, a="RefreshWallSearch")
    permission_system.authorize_instruction(catalog["RefreshWallSearch"], search_args, context)
    permissions.deny(actor, search, a="RefreshWallSearch")
    with pytest.raises(InstructionError) as refused:
        permission_system.authorize_instruction(catalog["RefreshWallSearch"], search_args, context)
    assert refused.value.code == "instruction.forbidden"


def test_align_design_keeps_terminal_receipt_across_maintenance_and_executor_release(
    run, allocation, monkeypatch,
):
    """维护扫描与手动派发重叠，执行者释放后过期调度仍保留原完成回执。"""
    roles, releases, _ = allocation
    point = run("CreateWallBlock", {"project": "portal", "kind": "inconsistency",
                                    "title": "Greeting", "content": "Update design."}).result["block"]
    receipt = run("ApplyWallAction", {"project": "portal", "action": "align-design", "block": point["id"]})
    assert receipt.status == "committed", receipt.error
    job = receipt.result["job"]
    resident = "resident_0123456789ab"
    role = "wall-work:portal:" + backend.digest(point["id"])
    inputs = []
    waits = []

    def submit(**options):
        roles[role] = resident
        inputs.append(options["business_ref"])
        return {"resident_id": resident, "lineage_id": "lineage_0123456789ab", "message_id": "msg_greeting"}

    from management_common.tasks import store as queue
    from management_common.tasks.attempts import attempt_scope

    def claim(owner):
        with queue.database().transaction() as c:
            return queue.claim_one(c, owner, backend.JOB_KIND, job["id"], owner_service="Web", lease_seconds=60)

    def wait(**options):
        if role not in roles:
            raise KeyError("Resident mutation locking requires a registered Resident: " + resident)
        waits.append(options["message_id"])
        if len(waits) == 1:
            assert claim("another-scanner") is None
        return {"message": 'WALL_RESULT: {"status":"completed","summary":"Updated design"}'}

    monkeypatch.setattr(backend.resident_handoff, "submit_invocation", submit)
    monkeypatch.setattr(backend, "_observe_result", wait)
    with attempt_scope(claim("web-scanner")):
        backend._run_job(job["id"])
    done = backend._read_state()["jobs"][job["id"]]
    assert done["status"] == "completed" and done["summary"] == "Updated design"
    for task_id, payload in backend._read_state()["resident_cleanup"].items():
        backend._run_cleanup(task_id, payload)
    assert releases and not roles
    assert backend._run_job(job["id"]) is None
    assert backend._read_state()["jobs"][job["id"]] == done
    assert inputs == [job["id"]] and waits == ["msg_greeting"]
    backend._scan(backend.project("portal", "owner"), "owner")
    board = run("GetWallBoard", {"project": "portal"}).result["board"]
    visible = next(item for item in board["jobs"] if item["id"] == job["id"])
    assert visible["status"] == "completed" and visible["summary"] == done["summary"]


def test_automation_patch_preserves_grants_and_plans(run, wall_project, monkeypatch):
    """A switch alone grants no repair right and never resets a saved account or cadence."""
    monkeypatch.setattr(backend, "_codex_account", lambda value: value)
    def update(**args):
        return run("UpdateWallAutomation", {"project": "portal", "enabled": True, **args}).raise_for_error()
    update(enabled=False, interval_minutes=300, auto_fix=False, backend_route_id="three",
           schedules={"verify": {"enabled": False, "interval_minutes": 480}})
    saved = update(schedules={"verify": {"enabled": True}})
    main = saved["automation"]
    assert (main["auto_fix"], main["interval_minutes"], main["backend_route_id"]) == (False, 300, "three")
    plan = saved["schedules"]["verify"]
    assert (plan["interval_minutes"], plan["backend_route_id"]) == (480, "three")
    update(auto_fix=True, interval_minutes=10)
    assert update(enabled=False)["automation"]["auto_fix"] is True
    assert update(interval_minutes=10080)["automation"]["interval_minutes"] == 10080
    assert update(backend_route_id="")["automation"]["backend_route_id"] == ""


def test_automation_first_enable_and_interval_limits(run, wall_project, tmp_path, monkeypatch):
    """Every enabled schedule validates its explicit interval before storing any changes."""
    from management_portal.features.wall import schedules
    from management_common.tasks import store as tasks
    root = tmp_path / "another"
    root.mkdir()
    (root / "SPEC.md").write_text("# Example")
    project = backend.project("portal", "owner")
    monkeypatch.setattr(backend, "_parent_registered", lambda pid: True)
    monkeypatch.setattr(backend, "_require_project_change", lambda *args: None)
    new = backend.register({"root":str(root), "project_id":project["project_id"]}, "owner")["project"]
    for item in (new, backend._default_project()):
        assert item["automation"]["auto_fix"] is False
    args = {"project": new["id"], "enabled": True}
    initial = run("UpdateWallAutomation", args).raise_for_error()["automation"]
    assert (initial["auto_fix"], initial["interval_minutes"]) == (False, 60)
    for interval in (10, 10080):
        backend.automation({**args, "schedules":{"verify":{"enabled":True, "interval_minutes":interval}}}, "owner")
        assert backend.project(new["id"], "owner")["schedules"]["verify"]["interval_minutes"] == interval
    before = backend.project(new["id"], "owner")
    def queued():
        with tasks.database().read() as conn:
            return {row["task_id"] for row in tasks.list_tasks(conn, kind=schedules.KIND, unfinished=True)}
    ids = queued()
    for value in (0, 9, 10081, 10.5, None):
        for change in ({"interval_minutes": value}, {"schedules":{"verify":{"enabled":False,"interval_minutes":value}}}):
            with pytest.raises(ValueError):
                backend.automation({**args, "auto_fix":True, **change}, "owner")
    assert run("UpdateWallAutomation", {**args, "interval_minutes":0}).error
    assert backend.project(new["id"], "owner") == before
    assert queued() == ids


def test_old_wall_seed_is_not_consent_to_fix():
    from management_portal.features.wall.store import _projects
    seed = {"enabled": False, "auto_fix": True, "interval_minutes": 60}
    saved = dict(seed, actor="owner", last_run=0, backend_route_id="three")
    projects = _projects([{"id": "unconfigured", "automation": seed},
                          {"id": "saved", "automation": saved}])
    assert projects["unconfigured"]["automation"]["auto_fix"] is False
    assert projects["saved"]["automation"] == saved
    assert projects["saved"]["automation"]["auto_fix"] is True
