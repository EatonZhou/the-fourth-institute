"""Run and TAU workbench tools dispatch directly to the Test domain."""

from . import api
from .tool_auth import authorized_actor

OWNER = "web"


def _request(inv):
    args = inv.arguments
    return {name: args[name] for name in ("select", "implementation") if name in args}


def preview(inv):
    actor = authorized_actor(inv)
    return {"plan": api.preview(_request(inv), actor=actor)}


def start(inv):
    actor = authorized_actor(inv)
    request = _request(inv)
    case_id = (inv.argument("case_id") or "").strip()
    if case_id and not isinstance(request.get("select"), dict):
        request = {"select": {"case_ids": [case_id]}, "implementation": {}}
    return {"run": api.start(request, actor=actor)}


def get(inv):
    actor = authorized_actor(inv)
    return {"run": api.get_run(inv.argument("run_id").strip(), actor=actor)}


def cancel(inv):
    actor = authorized_actor(inv)
    return {"run": api.cancel_run(inv.argument("run_id").strip(), actor=actor)}


def delete(inv):
    actor = authorized_actor(inv)
    return {"deletion": api.delete_runs(inv.argument("run_ids"), actor=actor)}


def rotate(inv):
    actor = authorized_actor(inv)
    return {"assignment": api.rotate_tau_resident(
        inv.argument("module_id").strip(), actor=actor,
        backend_route_id=(inv.argument("backend_route_id") or "").strip(),
    )}


def admission(inv):
    return {"admission": api.tau_admission(actor=authorized_actor(inv))}


def set_admission(inv):
    actor = authorized_actor(inv)
    return {"admission": api.set_tau_admission(
        inv.argument("paused"), inv.argument("expected_revision"), actor=actor,
    )}


HANDLERS = {
    "PreviewTestRun": preview,
    "StartTestRun": start,
    "GetTestRun": get,
    "CancelTestRun": cancel,
    "DeleteTestRuns": delete,
    "RotateTauResident": rotate,
    "GetTestAdmission": admission,
    "SetTestAdmission": set_admission,
}


def _replay_run(inv, references):
    actor = authorized_actor(inv)
    # A receipt lookup has no reason to relaunch an unclaimed executor.
    run = api.service().records.get(references["run"]["run_id"])
    from management_portal import permission_system
    if inv.name == "CancelTestRun" and not permission_system.allows(actor, inv.name, {"run_id": run["run_id"]}):
        raise PermissionError("无权取消测试运行")
    return {"run": run}


def _replay_receipt(inv, result):
    authorized_actor(inv)
    return result


def _replay_admission(inv, _references):
    current = admission(inv)
    if not current["admission"]["can_manage"]:
        raise PermissionError("无权更改测试受理状态")
    return current


REPLAY_VIEWS = {
    "StartTestRun": _replay_run,
    "CancelTestRun": _replay_run,
    "DeleteTestRuns": _replay_receipt,
    "RotateTauResident": _replay_receipt,
    "SetTestAdmission": _replay_admission,
}
