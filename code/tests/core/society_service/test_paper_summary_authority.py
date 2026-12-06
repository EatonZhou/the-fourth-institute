""":module: workflow.paper"""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.features.paper import summary_input
from management_portal.hatg import isa_client
from management_portal.hatg.contracts import InstructionContext
from management_portal.society_service.isa import runs
from management_portal.society_service.lineage import instruction_context, program_backlog
from management_portal.society_service.workflow import paper_summary
from management_portal.society_service.workflow.lineage_workflows import WorkflowBindings

PAPER = "paper_000000000001"
LEADER = "resident_000000000002"
BINDING = {"resident_id": "resident_000000000003", "lineage_id": "lineage_000000000004",
           "event_source_id": "source", "effect_id": "effect"}


@pytest.mark.parametrize("actor", ["reader", "resident_000000000005"])
def test_summary_cross_project_trigger_and_original_input(monkeypatch, actor):
    request = "req"
    handle = WorkflowBindings.prepare(BINDING, request_id=request)
    state = {"phase": "dispatching", "receipt": dict(handle)}
    job = dict(summary_input=state, actor=actor, kind="summary", paper_id=PAPER, job_id="job")
    monkeypatch.setattr(summary_input.store, "_paper_run_record_by_job_id", lambda *_: job)
    paper = Mock()
    monkeypatch.setattr(summary_input, "get_resource_service", lambda: paper)
    monkeypatch.setattr(paper_summary.Summary, "workflow", lambda self, graph=None: (BINDING, LEADER))
    monkeypatch.setattr(instruction_context, "_require_live_users", lambda _: None)

    def dispatch(lid, source, event, principal, **kwargs):
        assert principal == LEADER and lid == BINDING["lineage_id"]
        assert event.identity["initiated_by"]["id"] == actor
        assert instruction_context.event_context(event, principal).caller == LEADER
        return {"event": {"id": event.id}, "trigger_path_id": "path", "results": [
            {"target_id": "effect", "status": "executed", "typed_outputs": {
                "message_id": "original", "resident_id": BINDING["resident_id"]}}]}

    ports = SimpleNamespace(lineage_scope=lambda _: nullcontext(), read_lineage=lambda *a, **k: {},
        ensure_manager=lambda *a: None, dispatch_lineage_program_event=dispatch,
        observe_trigger_path=lambda *a: {}, get_lineage=lambda *a: {})
    monkeypatch.setattr(program_backlog, "_compiled_program", lambda _: {"event_sources": {
        "source": {"kind": "event_source", "event_type": "manual.triggered"}}})
    monkeypatch.setattr(program_backlog, "drain_event_backlog", lambda *a, **kw: {})
    domain = SimpleNamespace(emit_program_manual_event=lambda lid, payload, caller:
        program_backlog.emit_manual_event(lid, payload, caller, authority=ports))
    monkeypatch.setattr(runs, "domain", lambda: domain)

    def transport(caller, instruction, arguments, *, key, entry, paper_summary_request):
        assert instruction == "TriggerEvent" and caller == LEADER
        ctx = InstructionContext.from_payload(InstructionContext(caller, entry,
            paper_summary_request=paper_summary_request).to_payload())
        return runs.trigger_event(SimpleNamespace(context=ctx, argument=arguments.get,
            caller=ctx.caller, idempotency_key=key))

    from management_portal.society_service.resident import handoff
    from management_portal.workbench import native
    monkeypatch.setattr(isa_client, "call", transport)
    monkeypatch.setattr(handoff, "ensure_notification_listener", lambda: None)
    monkeypatch.setattr(handoff, "get_notification_hub", lambda: SimpleNamespace(sequence=0))
    monkeypatch.setattr(paper_summary.Summary, "target", lambda self: {
        key: BINDING[key] for key in ("resident_id", "lineage_id")})

    def observe(*, actor, resident_id, lineage_id, message_id):
        assert (actor, resident_id, lineage_id, message_id) == (
            LEADER, BINDING["resident_id"], BINDING["lineage_id"], "original")
        return {"result": {"message_id": message_id}}

    monkeypatch.setattr(handoff, "observe_invocation", observe)
    with paper_summary.summary_scope(actor=actor, job_id="job", paper_id=PAPER):
        def submitted(value):
            state["receipt"].update(input_message_id=value["message_id"])

        result = native.turn("paper", actor=actor, prompt="summary", cwd="", workflow={"name": "paper:summary"},
            resident_scope="paper:summary", business_ref="job", message_id=request,
            on_assigned=lambda value: state.update(receipt=value), on_submitted=submitted)
        assert result["message_id"] == "original"
        summary = paper_summary.current()
        assert summary.authorize(result, message=True) == LEADER
        with pytest.raises(PermissionError):
            summary.authorize({**result, "message_id": "other"}, message=True)
        with pytest.raises(PermissionError):
            summary.authorize({**handle, "event_id": "other"})
        paper.get.side_effect = PermissionError
        with pytest.raises(PermissionError):
            summary.authorize(result, message=True)
    assert paper_summary.current() is None


def test_summary_binding_uses_published_role_and_current_graph():
    from management_portal.features.paper.roles import _workflow
    from management_portal.workbench.store import Store
    from management_portal.society_service.workflow.lineage_workflows import _deliver_effect_config

    workflow = WorkflowBindings()
    store = Store()
    store.install()
    rid, lid = BINDING["resident_id"], BINDING["lineage_id"]
    with store.database.transaction() as db:
        db.execute("INSERT INTO apps VALUES ('page','owner','paper',2,1,now(),now(),'','paper')")
        db.execute("INSERT INTO versions SELECT 'page',rev,'','','','',now() FROM generate_series(1,2) rev")
        db.execute("INSERT INTO bindings SELECT 'page',rev,'main',%s FROM generate_series(1,2) rev", (lid,))
        db.execute("INSERT INTO binding_targets VALUES ('page',1,'main','residents',%s,%s),"
                   "('page',2,'main','residents',%s,'draft')", (paper_summary.ROLE,rid,paper_summary.ROLE))
    workflow.store.save({"lineage_id": lid, "resident_id": rid, "name": paper_summary.ROLE,
                         "steps": {"event": "source", "effect": "effect", "invoke": "route", "target": "target"}})
    config = _deliver_effect_config(_workflow(paper_summary.ROLE)["prompt"])
    graph = {"lineage_id": lid, "leader_resident_id": LEADER, "nodes": [{"id": LEADER}, {"id": rid}],
             "program": {"components": [{"id": "source", "config": {"event_type":"manual.triggered"}},
                                        {"id": "effect", "kind":"effect", "config": config}],
                         "wires": [{"id":"route","kind":"route","source":"source","target":"effect",
                                    "config":{"context_policy":"fresh"}},
                                   {"id":"target","kind":"target","source":"effect","source_port":"target","target":rid}]}}
    summary = paper_summary.Summary(PAPER, "job", "reader")
    assert summary.workflow(graph) == (BINDING, LEADER)
    prompt = _workflow(paper_summary.ROLE)["prompt"]
    text_only = {"text_only": True, "context": "fresh"}
    for constraints in (text_only, {"version": 1, **text_only}):
        config["script"] = _deliver_effect_config(prompt, execution_constraints=constraints)["script"]
        assert summary.workflow(graph) == (BINDING, LEADER)
    graph["program"]["wires"].append({"id":"extra","source":"source","target":"other"})
    with pytest.raises(PermissionError):
        summary.workflow(graph)
    graph["program"]["wires"].pop()
    from management_portal.society_service.lineage.effect_script import deliver_message_script
    for script in ("", _deliver_effect_config("custom prompt", execution_constraints=text_only)["script"],
                   deliver_message_script(prompt, lend_temporary_credentials=True),
                   _deliver_effect_config(prompt, execution_constraints={**text_only, "context": "session"})["script"]):
        config["script"] = script
        with pytest.raises(PermissionError):
            summary.workflow(graph)
