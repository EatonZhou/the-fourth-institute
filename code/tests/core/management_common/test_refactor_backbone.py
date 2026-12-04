"""Pre-rearrangement backbone across real Portal owners and PostgreSQL.

:module: operations.runtime
"""
from pathlib import Path
from uuid import uuid4

from management_portal.society_service.resident import protocol as resident_protocol
from tests.support.isa_test_support import ok
from tests.support.reader_ai_execution_support import install_execution_support
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401


def finish_turn(owners, support):
    message_id = "msg_" + uuid4().hex
    accepted = resident_protocol.deliver_resident_input({
        "resident_id": owners.resident_id,
        "message": {"message_id": message_id, "role": "user",
                    "content_parts": [{"type": "text", "text": "Backbone test input."}]},
    }, ACTOR)
    assert accepted["message_id"] == message_id and accepted["accepted"]
    control = support.run_until_idle(owners.resident_id)
    state = control["input_state"]
    assert state["state"] == "completed"
    assert len(support.transport.turns) == 1
    snapshot = owners.scheduler.snapshot(control["execution_id"])
    assert snapshot["status"] == "completed"
    assert support.outcomes[-1]["snapshot"]["request"]["agent_id"] == owners.resident_id
    conversation = resident_protocol.get_resident_conversation_snapshot(owners.resident_id, ACTOR)
    replies = [row for row in conversation["messages"] if row["message_id"] in state["reply_message_ids"]]
    assert len(replies) == 1
    assert support.transport.response_text in str(replies[0]["content_parts"])
    return control


def test_resident_turn_commits_provider_reply(owners, monkeypatch, tmp_path):
    """The actual admitted Resident input reaches one Worker claim and one durable reply.

    :module: execution.service
    """
    support = install_execution_support(owners, monkeypatch, tmp_path)
    finish_turn(owners, support)


def test_resident_turn_invokes_a_real_builtin_tool(owners, monkeypatch, tmp_path):
    """The fake Codex boundary requests the tool exposed by actual Harness assembly.

    :module: execution.harness
    """
    support = install_execution_support(owners, monkeypatch, tmp_path)
    original = support.transport.run_turn
    observed = []

    def turn_with_tool(thread_id, prompt, **options):
        observed.append(options["dynamic_tool_handler"]({
            "callId": "backbone-tool-call", "tool": "hatg_instruction",
            "arguments": {"instruction": "ListComponentTypes", "arguments": {}},
        }))
        return original(thread_id, prompt, **options)

    monkeypatch.setattr(support.transport, "run_turn", turn_with_tool)
    finish_turn(owners, support)
    assert len(observed) == 1 and observed[0]["success"]
    assert "component_types" in observed[0]["contentItems"][0]["text"]


def test_lineage_manual_event_runs_a_real_effect(owners):
    """The persisted program processes a manual event through its normal Effect owner.

    :module: lineage.hatg
    """
    from management_portal.society_service.graph import path_observation as trigger_path_observation

    source = "event_source_aabbbcccdd01"
    effect = "effect_aabbbcccdd02"
    wire = "wire_aabbbcccdd03"
    key = "backbone-manual-event"
    ok("ApplyLineageChanges", {"lineage_id": owners.lineage_id, "operations": [
        {"op": "create", "kind": "component", "value": {
            "id": source, "kind": "event_source", "title": "Manual smoke",
            "config": {"event_type": "manual.triggered"}}},
        {"op": "create", "kind": "component", "value": {
            "id": effect, "kind": "effect", "title": "Read component types",
            "config": {"script": "ListComponentTypes"}}},
        {"op": "create", "kind": "wire", "value": {
            "id": wire, "kind": "route", "source": source, "target": effect}},
    ]}, actor=ACTOR, key="backbone-graph")
    args = {"lineage_id": owners.lineage_id, "event_source_id": source}
    result = ok("TriggerEvent", args, actor=ACTOR, key=key)
    repeat = ok("TriggerEvent", args, actor=ACTOR, key=key)
    assert repeat["trigger_path_id"] == result["trigger_path_id"]
    trace = trigger_path_observation.observe(
        owners.lineage_id, {"trigger_path_id": result["trigger_path_id"]},
    )
    finished, = [step for step in trace["steps"]["items"]
                 if step["kind"] == "effect" and step["node_id"] == effect]
    assert finished["source_step_id"] is None and finished["wire_id"] == wire
    assert finished["status"] == "completed" and finished["activation_key"]


def test_publish_advances_release_and_records_one_healthy_publication(tmp_path, monkeypatch):
    """Publish to a real local Git remote and commit the healthy publication to PostgreSQL.

    :module: operations.deployment
    """
    from contextlib import ExitStack
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import os
    import shutil
    import threading

    from management_common import code_environment; from management_common.portal import release_events as portal_release_events
    from management_portal.execution.shared import service_runtime
    from scripts import portal_content_install, tfi_dev, tfi_development_runtime
    from tests.support.instance_test_support import select_instance

    main = tmp_path / "release"
    dev = tmp_path / "dev"
    remote = tmp_path / "remote.git"
    main.mkdir()
    remote.mkdir()
    git = tfi_dev.git
    git(main, "init", "-q", "-b", "main")
    git(main, "config", "user.name", "Backbone")
    git(main, "config", "user.email", "backbone@example.invalid")
    git(remote, "init", "--bare", "-q", "-b", "main")
    git(main, "remote", "add", "origin", str(remote))
    code = Path(__file__).resolve().parents[3]
    names = [p.name for p in code.glob("requirements*.txt")] + list(code_environment.DEPENDENCY_MANIFESTS)
    for name in code_environment.dependency_source_paths(names):
        path = main / "code" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(code / name, path)
    (main / "code/scripts/build_frontend_assets.py").write_text("# fixture asset builder\n")
    (main / "code/marker.txt").write_text("before")
    git(main, "add", ".")
    git(main, "commit", "-qm", "initial")
    before = git(main, "rev-parse", "HEAD")
    git(main, "worktree", "add", "-q", "-b", "dev", str(dev))
    for root in (main, dev):
        (root / "dependencies").symlink_to(code.parent / "dependencies", target_is_directory=True)
    instance = select_instance(monkeypatch, tmp_path / "instance", code=main / "code", dev=True, dev_code=dev / "code")
    runtime = instance.root / "runtime"
    runtime.mkdir(exist_ok=True)
    (dev / "code/marker.txt").write_text("after")
    # This miniature worktree contains publisher inputs and a marker. A full
    # distribution exercises the content installers in test_release_native_switches_pg.
    def install_marker(repo, commit, *, code_directory, instance_root, python):
        assert repo == main and commit == git(main, "rev-parse", "HEAD")
        assert Path(instance_root) == instance.root and Path(python).is_file()
        assert git(main, "show", f"{commit}:{code_directory}/marker.txt") == "after"
        return {"source": {"kind": "publication", "commit": commit}, "owners": {}}

    monkeypatch.setattr(portal_content_install, "install_published_content", install_marker)
    publish = tfi_dev.publish("backbone publish", paths=("code/marker.txt",), activate=False)
    sha = publish["commit"]
    assert sha != before and publish["push"]["ok"]
    assert git(main, "rev-parse", "HEAD") == git(remote, "rev-parse", "main") == sha
    assert (main / "code/marker.txt").read_text() == "after"
    # The disposable instance has no installed units. Model only the supervisor
    # boundary and use real loopback health reads through activate().
    from management_common.portal_service_control import ServiceControl
    from subprocess import CompletedProcess

    supervisor = []
    def run_control(*args, **kwargs):
        supervisor.append(tuple(args))
        return CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(tfi_development_runtime, "control",
                        lambda manifest: ServiceControl(platform="linux", runner=run_control))
    portal_release_events.install()
    sequence = portal_release_events.latest_sequence()
    request = runtime / "publication.json"
    receipt = runtime / "publication-result.json"
    request.write_text(json.dumps({"commit": sha, "parent_commit": before,
                                   "paths": ["code/marker.txt"], "receipt": str(receipt)}))
    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/health"
            payload = json.dumps({"ok": True, "deployment": self.server.deployment}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ExitStack() as fixtures:
        for name, port in (("release", 28086), ("dev", 28087), ("public", 28085)):
            server = fixtures.enter_context(ThreadingHTTPServer(("127.0.0.1", port), Health))
            server.deployment = name
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            fixtures.callback(worker.join)
            fixtures.callback(server.shutdown)
        result = tfi_development_runtime.apply_request(instance.root, request)
    assert set(result["health"]) == {"release", "dev", "public"}
    assert supervisor and all(any(arg.startswith("tfi-fixture-") for arg in command) for command in supervisor)
    assert json.loads(receipt.read_text()) == {
        "ok": True, "commit": sha, "requested_commit": sha,
        "components": result["components"], "quiesced": result["quiesced"],
        "release_event": result["release_event"],
        "health": {name: {"ok": True} for name in ("release", "dev", "public")},
    }
    event, = portal_release_events.after(sequence)
    assert event["commit"] == sha and event["previous_commit"] == before
    assert result["release_event"] == {"ok": True, "sequence": event["sequence"]}
