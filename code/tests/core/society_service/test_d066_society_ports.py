"""Lineage owner adapters retain operation and event provenance at the new ports.

:module: platform.core
"""

from types import SimpleNamespace

import pytest

from management_portal import permission_system
from management_portal.hatg.catalog import declaration
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import Invocation
from management_portal.society_service.lineage import graph_edits as lineage_graph_edits; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.isa import authorization_arguments, definition, residents
from management_portal.society_service.lineage.program_effect_execution import _family_note_context
from tests.support.family_familize_test_support import charters, lineage  # noqa: F401
from tests.support.family_tasks_test_support import configured_family  # noqa: F401
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401


LINEAGE = "lineage_aaaaaaaaaaaa"
FACADE = "resident_bbbbbbbbbbbb"
ROUTER = "resident_cccccccccccc"
MEMBER = "resident_dddddddddddd"
FAMILY = "fbi_eeeeeeeeeeee"
EFFECT = "effect_ffffffffffff"
REQUEST = "msg_" + "1" * 32
ROUTER_INPUT = "msg_" + "2" * 32


@pytest.mark.parametrize("preview", [False, True])
def test_lineage_changes_delegate_full_exact_permissions_before_applying(monkeypatch, preview):
    name = "GetLineageChangesPreview" if preview else "ApplyLineageChanges"
    args = {"lineage_id": LINEAGE, "operations": [
        {"op": "create", "kind": "component", "value": {"kind": "effect"}},
        {"op": "delete", "kind": "resident", "id": MEMBER},
    ]}
    invoked = Invocation(declaration(name), InstructionCall(name, args), InstructionContext(caller="alice", entry="web"), "")
    keys = ["lineage_id", "create_component", "delete_resident.lineage_id", "delete_resident.resident_id"]
    expected = list(zip(keys, [LINEAGE, LINEAGE, LINEAGE, MEMBER]))
    assert authorization_arguments(invoked.declaration, args, invoked.context)["_permission_operations"] == [
        {"element": f"ApplyLineageChanges:{key}", "resource_id": target}
        for key, target in expected
    ]

    def deny(actor, checks):
        assert actor == "alice"
        assert checks == [(f"{name}:{key}", target) for key, target in expected]
        return False

    def graph(_lineage_id, payload, _actor, *, include_lineage, authorize, creator_resident_id):
        assert payload["dry_run"] is preview and not include_lineage and not creator_resident_id
        authorize(lineage_graph_edits._lineage_change_requirements(
            LINEAGE, payload["program_operations"], payload["resident_ids"], {},
        ))
        pytest.fail("an operation was denied")

    monkeypatch.setattr(permission_system, "allows_elements", deny)
    monkeypatch.setattr(lineage_graph_edits, "apply_lineage_changes", graph)
    with pytest.raises(InstructionError, match="缺少图或职责操作的权限"):
        definition.apply_lineage_changes(invoked, preview=preview)


def test_replaced_single_edit_does_not_ask_for_the_old_batch_grant():
    request = {"lineage_id": LINEAGE, "operations": [{"op": "delete", "kind": "resident", "id": MEMBER}]}
    expected = [
        {"element": "ApplyLineageChanges:delete_resident.lineage_id", "resource_id": LINEAGE},
        {"element": "ApplyLineageChanges:delete_resident.resident_id", "resource_id": MEMBER},
    ]
    assert definition.lineage_changes_permission_arguments(request)["_permission_operations"] == expected
    with pytest.raises(InstructionError, match="不接受参数"):
        definition.lineage_changes_permission_arguments({**request, "_permission_operations": expected})


def test_graph_creation_provenance_cannot_be_set_in_public_value():
    args = {"lineage_id": LINEAGE, "near_resident_id": MEMBER, "operations": [
        {"op": "create", "kind": "component", "value": {"kind": "effect", "created_by_principal_id": ROUTER}},
    ]}
    with pytest.raises(ValueError, match="不可写字段.*created_by_principal_id"):
        definition.lineage_changes_permission_arguments(args)
    invocation = Invocation(
        declaration("ApplyLineageChanges"), InstructionCall("ApplyLineageChanges", args),
        InstructionContext(caller=MEMBER, entry="web"), "",
    )
    with pytest.raises(ValueError, match="不可写字段.*created_by_principal_id"):
        definition.apply_lineage_changes(invocation)


def test_permission_rpc_derives_as_reader_without_executing_an_edit(monkeypatch):
    from management_portal.society_service import contracts, server; from management_portal.society_service.lineage import state as lineage_state

    request = {"lineage_id": LINEAGE, "operations": [{"op": "delete", "kind": "resident", "id": MEMBER}]}
    method = "describe_lineage_change_permissions"
    monkeypatch.setattr(lineage_state, "lineage_access_projection",
                        lambda *_: pytest.fail("request derivation cannot read stored graph facts"))
    monkeypatch.setattr(definition, "apply_lineage_changes", lambda *_: pytest.fail("permission inspection cannot edit"))
    operation = contracts.operation_contract("lineage", method)
    handler, bound = server._bind_domain_call("lineage", method, [request], {"actor": "reader"})
    result = server._invoke_domain(operation, handler, bound)
    assert operation.mode == "read" and operation.in_process
    assert result["_permission_operations"][-1] == {
        "element": "ApplyLineageChanges:delete_resident.resident_id", "resource_id": MEMBER,
    }
    with pytest.raises(Exception, match="_permission_operations"):
        definition.describe_lineage_change_permissions({**request, "_permission_operations": []}, actor="reader")


def test_permission_workspace_projection_reads_only_an_existing_snapshot(monkeypatch):
    from contextlib import contextmanager
    from management_portal.society_service import contracts, permission_facts_projection, server

    SqlRows = SimpleNamespace(fetchall=lambda: [{"resident_id": MEMBER, "owned_workspace_id": "workspace_owned"}])
    statement = []

    @contextmanager
    def readonly_snapshot():
        def execute(sql):
            statement.append(sql)
            return SqlRows

        yield SimpleNamespace(execute=execute)

    def database(*, schema):
        assert schema == "society"
        return SimpleNamespace(readonly_snapshot=readonly_snapshot)

    monkeypatch.setattr(permission_facts_projection, "portal_database", database)
    method = "list_permission_resident_workspaces"
    operation = contracts.operation_contract("projection", method)
    handler, bound = server._bind_domain_call("projection", method, [], {})
    assert operation.mode == "read" and operation.in_process
    assert server._invoke_domain(operation, handler, bound) == {MEMBER: "workspace_owned"}
    assert len(statement) == 1 and "deleted_at IS NULL" in statement[0]


def test_automatic_intake_cannot_override_a_pending_lifecycle_hold(monkeypatch):
    from contextlib import nullcontext
    from management_portal.society_service.resident import management_domain as resident_management_domain, record_domain as resident_record_domain

    record = {"resident_id": MEMBER, "intake_open": False}
    locked = False

    def within_lock(_resident_id):
        nonlocal locked
        locked = True
        return nullcontext()

    def pending(resident_id):
        assert resident_id == MEMBER and locked
        return {"operation": "clear_context", "status": "waiting"}

    monkeypatch.setattr(resident_record_domain, "state_lock", within_lock)
    monkeypatch.setattr(resident_record_domain, "find_resident_canonical", lambda _: record)
    monkeypatch.setattr(resident_record_domain, "lifecycle_operations", lambda: SimpleNamespace(pending=pending))
    monkeypatch.setattr(resident_management_domain, "ensure_resident_visible_to_actor", lambda *_: None)
    monkeypatch.setattr(resident_management_domain, "_commit_manual_resident_intake_state",
                        lambda *_, **__: pytest.fail("automation must not reopen a lifecycle hold"))
    result = resident_management_domain._change_resident_intake_state(MEMBER, FACADE, "open", allow_quota_override=False)
    assert result == {"intake_state": "closed", "quota_override_pending": False}


def test_effect_shared_json_is_copy_based_and_budgeted():
    from management_portal.society_service.lineage.effect_script import Interpreter, parse

    text = """modified=$(json_set value:=${arguments.object} path:=["branch","added"] item:={"new":true})
original=$(json_get value:=${arguments.object} path:=["branch","added"])
current=$(json_get value:=${modified.value} path:=["branch","added"])
output original:=${original.value} current:=${current.value}"""
    tree = {"branch": {"existing": [1, 2]}}
    variables = {"arguments": {"object": tree}}
    def execute(_):
        pytest.fail("pure JSON operations cannot call a domain instruction")

    script = parse(text)
    output = Interpreter(script, variables, execute).run()
    assert output.status == "succeeded"
    assert output.outputs == {"original": None, "current": {"new": True}}
    assert tree == {"branch": {"existing": [1, 2]}}
    assert Interpreter(script, variables, execute, max_calls=2).run().error.code == "effect.script_call_limit"


def test_family_routing_recovers_legacy_receipt_after_dispatch_table_retirement(future_creation_store):
    from management_common.json_columns import json_text
    from management_portal.society_service.family import task_receipts as family_task_receipts
    from management_portal.society_service.state_store import get_lineage_data_store
    from management_portal.society_service.resident import domain as resident_domain
    from tests.support.resident_creation_test_support import _new_session_payload

    record = resident_domain.register_resident(_new_session_payload("Family receipts fixture"), "sample_admin")
    lineage_id = record["lineage_id"]
    cell = f"family.{FAMILY}.dispatch_receipts"
    receipt = {"message_id": ROUTER_INPUT, "target_id": ROUTER, "facade_id": FACADE,
               "source_message_id": REQUEST, "trigger": "route"}
    with get_lineage_data_store().database.transaction() as connection:
        connection.execute("INSERT INTO lineage_shared_state(lineage_id,cells_json) VALUES(%s,%s)",
                           (lineage_id, json_text({"cells": {cell: {ROUTER_INPUT: receipt}}})))
        assert connection.execute("SELECT to_regclass('family_task_dispatches') AS table_name").fetchone()["table_name"] is None
    assert family_task_receipts.route_source(lineage_id, ROUTER, ROUTER_INPUT) == (FACADE, REQUEST)
    assert family_task_receipts.task_targets(lineage_id, FACADE, [REQUEST]) == [
        {"message_id": ROUTER_INPUT, "target": ROUTER, "facts": {"message_id": REQUEST}},
    ]
    assert family_task_receipts.route_source(lineage_id, MEMBER, ROUTER_INPUT) is None


def test_workflow_binding_installs_with_exact_graph_operations_and_reuses_ids(future_creation_store, monkeypatch):
    from management_portal.hatg import isa_client; from management_portal.society_service.workflow import lineage_workflows
    from management_portal.society_service.resident import domain as resident_domain
    from tests.support.isa_test_support import ok
    from tests.support.resident_creation_test_support import _new_session_payload

    actor = "sample_admin"
    resident = resident_domain.register_resident(_new_session_payload("Workflow holder"), actor)
    lineage_id, resident_id = resident["lineage_id"], resident["resident_id"]
    writes = []

    def call(actor, instruction, arguments, **options):
        assert instruction in {"GetLineage", "ApplyLineageChanges"}
        if instruction == "ApplyLineageChanges":
            writes.append(arguments["operations"][0])
        return ok(instruction, arguments, actor=actor, **options)

    monkeypatch.setattr(isa_client, "call", call)
    workflows = lineage_workflows.WorkflowBindings()
    options = {"actor": actor, "lineage_id": lineage_id, "resident_id": resident_id, "name": "test",
               "title": "Official workflow", "prompt": "First prompt"}
    binding = workflows.install(**options)
    assert workflows.install(**options) == binding
    assert [operation["ref"] for operation in writes] == ["event", "effect", "target", "invoke"]
    assert workflows.install(**{**options, "prompt": "Updated prompt"}) == binding
    assert writes[-1]["kind"] == "component" and writes[-1]["id"] == binding["effect_id"]

    from management_portal.society_service.lineage.effect_script import deliver_message_script
    initial = deliver_message_script("Managed script A")
    desired = deliver_message_script("Managed script B")
    owned = {**options, "name": "managed", "effect_config": {"script": initial, "endpoints": ["target"]},
             "is_owned_effect": {initial, desired}.__contains__, "include_envelope": True}
    custom_binding = workflows.install(**owned)
    graph = lineage_workflows.lineage_graph(actor, lineage_id)
    assert next(wire for wire in graph["program"]["wires"]
                if wire["target"] == custom_binding["effect_id"])["config"]["include_envelope"] is True
    assert workflows.install(**owned) == custom_binding
    updated = {**owned, "effect_config": {**owned["effect_config"], "script": desired}}
    assert workflows.install(**updated) == custom_binding
    assert writes[-1]["changes"]["config"]["script"] == desired
    ok("ApplyLineageChanges", {"lineage_id": lineage_id, "operations": [{
        "op": "update", "kind": "component", "id": custom_binding["effect_id"],
        "changes": {"config.script": deliver_message_script("Hand-edited")},
    }]})
    with pytest.raises(ValueError, match="已自定义"):
        workflows.install(**updated)


def test_effect_preparation_and_release_compose_the_same_input():
    from management_portal.society_service.lineage import primitives as lineage_primitives, program_effect_rules as lineage_program_effect_rules

    event = lineage_primitives.LineageEvent("event_123", "manual.triggered")
    invocation = lineage_primitives.EffectInvocation("effect_123", event, {
        "prompt": "User input", "content_parts": [{"type": "file", "resource_id": "file_fixture"}],
    })
    arguments = {"resident_id": MEMBER, "context_policy": "fresh", "message": {
        "message_id": REQUEST, "content_parts": [{"type": "text", "text": "Fixed prompt"}],
    }}
    prepare = lineage_program_effect_rules.prepare_call_arguments
    prepared = prepare("PrepareResidentInput", arguments, invocation)
    assert prepared == prepare("DeliverMessage", arguments, invocation)
    assert prepared["message"]["message_id"] == REQUEST
    assert prepared["message"]["content_parts"][0]["text"] == "Fixed prompt\n\nUser input"
    assert prepared["message"]["content_parts"][1] == invocation.arguments["content_parts"][0]


def test_workflow_trigger_keeps_domain_payload_separate_from_authority(monkeypatch):
    from management_portal.hatg import isa_client; from management_portal.society_service.workflow import lineage_workflows

    recorded = []

    def call(actor, instruction, arguments, **options):
        recorded.append((actor, instruction, arguments, options))
        return {"event_id": "event_current", "trigger_path_id": "trigger_path_current",
                "delivery": {"results": [{"target_id": EFFECT, "status": "executed",
                                          "typed_outputs": {"resident_id": MEMBER, "message_id": REQUEST}}]}}

    monkeypatch.setattr(isa_client, "call", call)
    workflows = lineage_workflows.WorkflowBindings()
    binding = {"lineage_id": LINEAGE, "resident_id": MEMBER, "event_source_id": "event_source_early", "effect_id": EFFECT}
    metadata = {"business_context": {"application": "studio", "subject_ref": "draft",
                                     "group_ref": "case", "attempt_ref": "run"}}
    payload = {"studio_request": {"message_id": REQUEST}}
    options = {"actor": FACADE, "prompt": "Original input", "request_id": "stored-job", "message_metadata": metadata}
    receipt = workflows.trigger(binding, payload=payload, **options)
    assert receipt["message_id"] == REQUEST
    actor, instruction, arguments, call_options = recorded[0]
    assert (actor, instruction) == (FACADE, "TriggerEvent")
    assert call_options["key"] == workflows.prepare(binding, request_id="stored-job")["idempotency_key"]
    assert arguments["payload"] == {**payload, "message_metadata": metadata}
    assert set(payload) == {"studio_request"}
    for forbidden in ("actor", "temporary_credentials", "message_metadata"):
        with pytest.raises(ValueError, match=forbidden):
            workflows.trigger(binding, payload={**payload, forbidden: "injected"}, **options)
    assert len(recorded) == 1


def test_restart_assembly_preserves_context_and_cannot_cancel(monkeypatch):
    from management_portal.society_service.resident import domain as resident_domain

    contract = declaration("RestartSession")
    context = InstructionContext(caller="alice", entry="web")
    args = {"resident_id": MEMBER, "account_id": "codex_two"}
    for old in ("context_strategy", "operation", "active_execution_policy"):
        with pytest.raises(InstructionError, match="不接受参数"):
            contract.validate_arguments({**args, old: "cancel"})

    def restart(resident_id, actor, body):
        assert resident_id == MEMBER and actor == "alice"
        assert body == {"target_account": "codex_two", "operation": "switch_account"}
        return {"status": "waiting", "restart_id": "restart-1"}

    monkeypatch.setattr(resident_domain, "restart_resident_session", restart)
    request = Invocation(contract, InstructionCall("RestartSession", args), context, "")
    assert residents.restart_session(request)["restart_id"] == "restart-1"


@pytest.mark.parametrize("mutation", [None, "author", "receipt", "subject", "request", "reassign", "other-effect"])
def test_route_relay_capability_is_bound_to_the_persisted_router_input(monkeypatch, mutation):
    view = {"function_blocks": [{
        "id": FAMILY, "family": {"facade": FACADE, "router": ROUTER, "members": [MEMBER]},
        "elements": [{"id": EFFECT, "kind": "component", "key": "route_relay"}],
    }]}
    context = InstructionContext(caller="alice", entry="lineage")
    ref = f"family-route/{FACADE}/message/{REQUEST}"
    event = SimpleNamespace(type="resident.work_finished", subject_resident_id=ROUTER,
                            payload={"message_id": ROUTER_INPUT, "input_business_ref": ref})
    args = {"resident_id": FACADE, "message_id": REQUEST, "member_id": MEMBER}
    if mutation == "subject":
        event.subject_resident_id = MEMBER
    if mutation == "request":
        args["message_id"] = ROUTER_INPUT
    if mutation == "reassign":
        args["reassign"] = True
    repository = SimpleNamespace(
        message=lambda resident_id, message_id: {"author_id": FACADE if mutation != "author" else MEMBER}
        if (resident_id, message_id) == (ROUTER, ROUTER_INPUT) else None,
        message_business_ref=lambda *_: ref if mutation != "receipt" else "different-reference",
    )
    monkeypatch.setattr(resident_conversation_stream, "get_repository", lambda: repository)
    effect = EFFECT if mutation != "other-effect" else "effect_999999999999"
    authorized = _family_note_context(view, effect, "RelayRequest", args, context, lineage_id=LINEAGE, event=event)
    assert authorized.caller == (FACADE if mutation is None else context.caller)
