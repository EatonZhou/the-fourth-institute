"""Society's executable definitions at the no-alias ISA cutover.

:module: platform.core
"""
from tests.cases.runtime_configuration_support import configure_runtime
from management_common.runtime_configuration import configuration
from pathlib import Path

from copy import deepcopy
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

from management_portal.society_service import (
    effect_script_candidate,
    domain_work_storage,
    family_tasks,
    instruction_name_migration as migration,
    lineage_aggregate,
    lineage_effect_script_journal as journal,
    lineage_lifecycle,
    server,
    system_workflow_switches,
)
from management_portal.society_service.templates import builtins, marketplace, store
from tests.cases.test_lineage_generic_primitives import ACTOR, WORK_A, _worker, primitive_store  # noqa: F401


# Shapes from the pre-cutover distribution's lineage_components.config_json
# and lineage_edges.config_json, with unrelated arguments omitted.
EFFECT_CONFIG = {
    "endpoints": [],
    "script": (
        'checked=$(PreviewPromptInjection resident_id="${event.subject_resident_id}")\n'
        'output result="${checked}"'
    ),
}
WIRE_CONFIG = {
    "invoke_profiles": {"effect": {"arguments": {"family_tasks": {"value": {
        "queue": {"guide": "必要时 ReorderMailbox 调整顺序", "prompt": "", "role": "steward"},
        "recovery": {
            "guide": "用CheckFamilyRecovery查看原故障；用 OpenIntake(open=true) 恢复接单。",
            "prompt": "",
            "role": "steward",
        },
        "route_review": {"guide": "核对 CheckFamilyRecovery。", "prompt": "", "role": "steward"},
    }}}}},
}
EFFECT_ID = "effect_a11a11a11a11"
SOURCE_ID = "event_source_b22b22b22b22"
WIRE_ID = "wire_c33c33c33c33"
TARGET_WIRE_ID = "wire_d44d44d44d44"


def test_definition_cutover_rejects_inflight_then_resumes_without_rewriting_history(
    primitive_store, monkeypatch, capsys,
):
    created = lineage_lifecycle.create_lineage({
        "title": "Old ISA configuration",
        "nodes": [_worker(WORK_A)],
        "edges": [],
        "program": {
            "components": [
                {"id": SOURCE_ID, "kind": "event_source", "config": {"event_type": "manual.triggered"}},
                {"id": EFFECT_ID, "kind": "effect", "config": {**EFFECT_CONFIG, "endpoints": ["target"]}},
            ],
            "wires": [
                {"id": WIRE_ID, "kind": "route", "source": SOURCE_ID,
                 "target": EFFECT_ID, "config": WIRE_CONFIG},
                {"id": TARGET_WIRE_ID, "kind": "target", "source": EFFECT_ID, "target": WORK_A},
            ],
        },
    }, ACTOR)
    lineage_id = created["lineage_id"]
    catalog = lineage_aggregate.lineage_catalog_store()
    before = catalog.get(lineage_id)
    configless = next(item for item in before["program"]["wires"] if item["id"] == TARGET_WIRE_ID)
    assert "config" not in configless
    script_sha = sha256(EFFECT_CONFIG["script"].encode()).hexdigest()
    journal.begin(lineage_id, "open-activation", effect_id=EFFECT_ID, trigger_path_id="",
                  script_sha=script_sha, source={"source_wire_id": WIRE_ID})
    journal.record_call_started(lineage_id, "open-activation", "c1", {
        "instruction": "PreviewPromptInjection", "caller": ACTOR,
        "instruction_id": "inst_lin_11111111111111111111",
    })
    open_journal = journal.load(lineage_id, "open-activation")
    report = {
        "blocked_count": 1,
        "blockers": [{"kind": "effect_activation", "lineage_id": lineage_id,
                      "effect_id": EFFECT_ID, "activation_key": "open-activation", "wire_id": WIRE_ID,
                      "journal_status": "running", "step_status": "running",
                      "trigger_path_id": open_journal["trigger_path_id"],
                      "calls": [{"position": "c1", "status": "executing",
                                 "instruction_id": "inst_lin_11111111111111111111"}]}],
    }
    list_work = domain_work_storage.list_work

    def read_work(connection, table, identity):
        assert connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        return list_work(connection, table, identity)

    with monkeypatch.context() as patch:
        def forbid_catalog():
            pytest.fail("Read-only preflight opened the ordinary owner store")

        patch.setattr(lineage_aggregate, "lineage_catalog_store", forbid_catalog)
        patch.setattr(domain_work_storage, "list_work", read_work)
        patch.setattr(sys, "argv", ["society", "--check-isa-name-migration"])
        assert server.main() == 2
        assert json.loads(capsys.readouterr().out) == {**report, "deferred_count": 0, "deferred": []}
    with pytest.raises(RuntimeError, match="open-activation"):
        migration.migrate()
    assert catalog.get(lineage_id) == before
    assert journal.load(lineage_id, "open-activation") == open_journal

    journal.record_call(lineage_id, "open-activation", "c1", {
        "instruction": "PreviewPromptInjection", "caller": ACTOR,
        "status": "committed", "ok": True, "result": {},
    })
    journal.finish(lineage_id, "open-activation", status="succeeded", outputs={})
    history = journal.load(lineage_id, "open-activation")
    assert history["calls"]["c1"]["instruction"] == "PreviewPromptInjection"
    assert migration.check()["blocked_count"] == 0
    monkeypatch.setattr(sys, "argv", ["society", "--check-isa-name-migration"])
    assert server.main() == 0
    assert json.loads(capsys.readouterr().out) == {"blocked_count": 0, "blockers": [], "deferred_count": 0, "deferred": []}
    monkeypatch.setattr(sys, "argv", ["society", "--apply-isa-name-migration"])
    assert server.main() == 0
    after = catalog.get(lineage_id)
    assert after["revision"] == before["revision"] + 1
    assert after["layout_revision"] == before["layout_revision"]
    assert next(item for item in after["program"]["wires"] if item["id"] == TARGET_WIRE_ID) == configless
    effect = next(item for item in after["program"]["components"] if item["id"] == EFFECT_ID)
    assert effect["config"]["script"] == EFFECT_CONFIG["script"].replace(
        "PreviewPromptInjection", "GetPromptInjectionPreview",
    )
    wire = next(item for item in after["program"]["wires"] if item["id"] == WIRE_ID)
    tasks = wire["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]
    assert tasks["queue"]["guide"] == "必要时 MoveMailboxItems 调整顺序"
    assert tasks["recovery"]["guide"] == "用Use the owning Family workflow and shared state查看原故障；用 SetIntakeOpen(open=true) 恢复接单。"
    assert tasks["route_review"]["guide"] == "核对 Use the owning Family workflow and shared state。"
    assert journal.load(lineage_id, "open-activation") == history
    migration.migrate()
    assert catalog.get(lineage_id) == after


def test_old_store_snapshot_and_builtin_restore_share_executable_normalization(monkeypatch):
    legacy = {
        "kind": "script", "category": "apply", "title": "Old script", "description": "",
        "targets": ["canvas"], "parameters": [],
        "body": {"script": 'OpenIntake open:=true\n# OpenIntake', "endpoints": []},
    }
    monkeypatch.setattr(marketplace, "is_admin", lambda _: False)
    source = store.save(legacy, "publisher")
    public = marketplace.publish(source["template_id"], "publisher")["item"]
    installed = marketplace.install(public["store_id"], "installer")["template"]
    assert installed["body"]["script"] == "SetIntakeOpen open:=true\n# OpenIntake"
    assert not installed["store_status"]["locally_modified"]
    assert public["instructions_used"] == ["SetIntakeOpen"]
    with store.database().read() as connection:
        before = marketplace.items(connection)
    assert before[0]["body"] == legacy["body"]
    assert before[0]["content_hash"] == store.content_hash(legacy)

    builtin = {**legacy, "template_id": "template_11aa11aa11aa", "builtin_key": "old_script"}
    monkeypatch.setattr(builtins, "definitions", lambda: [builtin])
    restored = store.restore(builtin["template_id"], "installer")
    assert restored["body"] == installed["body"]
    store.migrate_instruction_names()
    assert store.get(source["template_id"])["version"] == source["version"] + 1
    assert store.get(installed["template_id"])["version"] == installed["version"]
    with store.database().read() as connection:
        assert marketplace.items(connection) == before


def test_candidate_evidence_remains_verifiable_and_delivery_prompts_are_normalized():
    draft = {
        "script": 'DeliverMessage resident_id="${endpoint.target}" message="请用OpenTerminal继续"',
        "endpoints": ["target"],
        "description": "Old approval evidence: OpenTerminal",
        "requested_by": ACTOR,
        "confirm_by": ACTOR,
    }
    draft["hash"] = effect_script_candidate.digest(draft)
    config = {"script": "# OpenTerminal", "endpoints": [], "script_draft": draft}
    before = deepcopy(config)
    assert migration.normalize_component_config(config) == before
    reviewed = effect_script_candidate.review_config(config, ACTOR, draft["hash"], "confirm")
    assert "请用CreateTerminal继续" in reviewed["script"]
    assert config == before
    assert migration.normalize_script('result=$("Open"InTake)') == 'result=$("Open"InTake)'
    assert migration.normalize_script('result=$("Open"Intake)') == "result=$(SetIntakeOpen)"


def test_pending_hold_diagnostics_exposes_status_and_ids_only():
    assert migration._delivery_status({
        "claim_token": "delivery-1",
        "event": {"payload": {"trigger_path_id": "trigger_path_abcdefabcdef", "prompt": "omitted"}},
        "recovery_blocked": {"activation_key": "effect:held", "instruction_id": "inst_lin_held",
                             "requires_resolution": True, "receipt": "omitted"},
    }) == {
        "delivery_id": "delivery-1",
        "trigger_path_id": "trigger_path_abcdefabcdef",
        "activation_key": "effect:held",
        "instruction_id": "inst_lin_held",
        "status": "blocked",
        "requires_resolution": True,
    }


@pytest.mark.parametrize(("trigger", "historical", "current_name"), [
    ("queue", "_PRE_UNIFIED_QUEUE_GUIDE", "MoveMailboxItems"),
    pytest.param("recovery", "_PRE_DIRECT_RECOVERY_GUIDE", "RequeueMessage",
                 id="recovery-_PRE_DIRECT_RECOVERY_GUIDE-SetIntakeOpen"),
    ("route_review", "_PRE_DIRECT_RECOVERY_ROUTE_REVIEW_GUIDE", "ResolveRelayedRequest"),
])
def test_family_default_guides_upgrade_in_original_and_normalized_templates(trigger, historical, current_name):
    legacy_guide = getattr(family_tasks, historical)
    renamed_guide = migration.normalize_prompt(legacy_guide)
    assert legacy_guide != renamed_guide
    route = family_tasks.TASKS[trigger][0]
    assert current_name in family_tasks.defaults(route)[trigger]["guide"]

    def normalized_entry(guide):
        entry = {"guide": guide, "prompt": "自定义每轮目标 ${facts}"}
        config = {"invoke_profiles": {"effect": {"arguments": {
            "family_tasks": {"value": {trigger: entry}},
        }}}}
        template = {"body": {"wires": [{"config": config}]}}
        current = migration.normalize_template(template)["body"]["wires"][0]["config"]
        assert current == migration.normalize_wire_config(config)
        return current["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"][trigger]

    assert family_tasks.saved_fields(trigger, {"guide": legacy_guide}) == {}
    installed = normalized_entry(legacy_guide)
    assert installed["guide"] == renamed_guide
    assert family_tasks.saved_fields(trigger, installed) == {"prompt": installed["prompt"]}
    custom_guide = legacy_guide + "\n保持这个 Family 的自定义处理步骤。"
    assert family_tasks.saved_fields(trigger, {"guide": custom_guide}) == {"guide": custom_guide}
    customized = normalized_entry(custom_guide)
    assert customized["guide"] == renamed_guide + "\n保持这个 Family 的自定义处理步骤。"
    assert family_tasks.saved_fields(trigger, customized) == customized


def test_family_default_summary_uses_message_watermark_and_keeps_recent_layer():
    for trigger, legacy, current in (
        ("summary", family_tasks._VERSIONED_SUMMARY_GUIDE, "consolidated_message_ids"),
        ("progress", family_tasks._VERSIONED_PROGRESS_GUIDE, "source_versions"),
    ):
        route = family_tasks.TASKS[trigger][0]
        default = family_tasks.defaults(route)[trigger]["guide"]
        assert "expected_revision" in legacy
        assert family_tasks.saved_fields(trigger, {"guide": migration.normalize_prompt(legacy)}) == {}
        assert current in default
        assert "expected_revision" not in default
    summary = family_tasks.defaults("request_summary")["summary"]["guide"]
    assert "pending_message_ids" in summary
    assert "近期层由成员本人维护" in summary


@pytest.mark.parametrize("blocked", [False, True])
def test_normal_startup_never_runs_explicit_migration(monkeypatch, blocked):
    calls = []

    def migrate():
        calls.append("migration")
        if blocked:
            raise RuntimeError("unsettled Effect work")

    monkeypatch.setattr(migration, "migrate", migrate)
    monkeypatch.setattr(system_workflow_switches, "restore", lambda: calls.append("restore"))
    monkeypatch.setattr(server.DrainingStreamServer, "serve_forever", lambda *_: calls.append("serve"))
    monkeypatch.setattr(server, "_start_resident_context_worker", lambda: None)
    from management_portal.society_service.script_runs import worker as script_worker
    monkeypatch.setattr(script_worker, "start_worker", lambda: None)
    monkeypatch.setattr(server.threading.Thread, "start", lambda _: None)
    service = object.__new__(server.SocietyServiceServer)
    service.projections_enabled = True
    for name in ("instruction_maintenance", "resident_conversation_event_relay",
                 "resident_resource_projection", "family_resource_projection",
                 "effect_recovery_worker", "coordinator"):
        setattr(service, name, SimpleNamespace(start=lambda name=name: calls.append(name)))
    for _ in range(3):
        service.serve_forever()
    assert "migration" not in calls
    assert calls.count("restore") == 3
    assert calls.index("effect_recovery_worker") < calls.index("coordinator") < calls.index("serve")



@pytest.mark.parametrize("blocked", [False, True])
def test_explicit_cli_runs_owner_without_starting_service(monkeypatch, capsys, blocked):
    calls = []
    def migrate():
        calls.append("migrate")
        if blocked:
            raise RuntimeError("unsettled Effect work")
    monkeypatch.setattr(migration, "migrate", migrate)
    monkeypatch.setattr(server.loaded_modules, "track", lambda: pytest.fail("service startup"))
    monkeypatch.setattr(sys, "argv", ["society", "--apply-isa-name-migration"])
    if blocked:
        with pytest.raises(RuntimeError, match="unsettled Effect"):
            server.main()
        assert capsys.readouterr().out == ""
    else:
        assert server.main() == 0
        assert json.loads(capsys.readouterr().out)["ok"] is True
    assert calls == ["migrate"]


def test_normal_startup_migration_query_budget(primitive_store, monkeypatch, record_property):
    """Measure only the moved migration branch; other startup owners are stubs."""
    import time
    import psycopg
    lineage_lifecycle.create_lineage({
        "title": "Already migrated startup budget", "nodes": [_worker(WORK_A)], "edges": [],
    }, ACTOR)
    migration.migrate()
    counts = {"sql": 0, "enumerations": 0}
    execute = psycopg.Connection.execute
    enumerate_ids = migration._current_lineage_ids
    def counted_execute(self, *args, **kwargs):
        counts["sql"] += 1
        return execute(self, *args, **kwargs)
    def counted_ids(connection):
        counts["enumerations"] += 1
        return enumerate_ids(connection)
    monkeypatch.setattr(psycopg.Connection, "execute", counted_execute)
    monkeypatch.setattr(migration, "_current_lineage_ids", counted_ids)
    start = time.perf_counter()
    migration.migrate()
    before = {**counts, "ms": (time.perf_counter()-start)*1000}
    assert before["enumerations"] == 2
    assert before["sql"] > 0
    counts.update(sql=0, enumerations=0)
    monkeypatch.setattr(system_workflow_switches, "restore", lambda: None)
    monkeypatch.setattr(server.DrainingStreamServer, "serve_forever", lambda *_: None)
    service = object.__new__(server.SocietyServiceServer)
    service.projections_enabled = False
    service.instruction_maintenance = SimpleNamespace(start=lambda: None)
    service.coordinator = SimpleNamespace(start=lambda: None)
    start = time.perf_counter()
    for _ in range(3):
        service.serve_forever()
    after = {**counts, "ms": (time.perf_counter()-start)*1000, "starts": 3}
    record_property("migration_branch_budget", json.dumps({"before_one_start": before, "after": after}))
    assert counts == {"sql": 0, "enumerations": 0}


# Capture product functions before primitive_store installs its synthetic port.
from management_portal.society_service import resource_client as _resource_client, lineage_state as _lineage_state
_REAL_SYNC_LINEAGE = _resource_client.sync_lineage
_REAL_SYNC_IDENTITY = _lineage_state._sync_lineage_resource_identity


@pytest.mark.parametrize('resource_available', [False, True])
def test_family_cutover_uses_real_resource_rpc(primitive_store, monkeypatch, resource_available):
    """Real PG, signed socket dispatch and Resource projection; no fake Resource."""
    import tempfile
    import threading
    import socketserver
    from pathlib import Path
    from management_common.projection_receipts import CommittedProjectionError
    from management_portal.resources.service import ResourceService
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.transport import ResourceServiceClient
    from management_portal.resources import server as resource_server
    from management_portal.society_service import family_role_composition, resident_record_domain, resident_runtime_domain
    from management_portal.society_service.templates import role_recipes
    from tests.cases.test_resource_service_process import FakePublisher

    created = lineage_lifecycle.create_lineage({
        'title':'Family cutover actual RPC', 'nodes':[_worker(WORK_A),_worker('resident_112233445566'),_worker('resident_6677889900aa')], 'edges':[],
    }, ACTOR)
    catalog=lineage_aggregate.lineage_catalog_store()
    before=catalog.get(created['lineage_id'])
    parent={'id':'fbi_123456abcdef', 'title':'Historical Family', 'elements':[],
            'family':{'title':'Historical Family','facade':'resident_112233445566','router':'resident_6677889900aa','steward':WORK_A,'members':[]}}
    parent.update(created_at=before['created_at'],created_by=ACTOR,updated_at=before['updated_at'],updated_by=ACTOR)
    before['function_blocks']=[parent]
    source={'template_id':role_recipes.references()['steward'],'version':5,
            'body':deepcopy(role_recipes.definition('steward'))}
    source['body']['duties']=[d for d in source['body']['duties'] if d['key']!='info_forward']
    family_role_composition.install(before,parent,'steward',source,ACTOR)
    catalog.upsert(before)
    before=catalog.get(created['lineage_id'])
    family_resource=next(b['family']['resource_id'] for b in before['function_blocks'] if b.get('family'))
    original_ids={b['id'] for b in before['function_blocks']}
    expected=deepcopy(before)
    migration._normalize_definition(expected)
    assert len({b['id'] for b in expected['function_blocks']} - original_ids)==1

    # Restore the real projection port after fixture-only historical setup.
    monkeypatch.setattr(_resource_client,'sync_lineage',_REAL_SYNC_LINEAGE)
    monkeypatch.setattr(_lineage_state,'_sync_lineage_resource_identity',_REAL_SYNC_IDENTITY)
    monkeypatch.delitem(_lineage_state.resource_port.__dict__,'sync_lineage',raising=False)
    record=resident_record_domain.find_resident(WORK_A)
    instructions=Path(resident_record_domain.resident_instructions_path(record))
    instructions.parent.mkdir(parents=True,exist_ok=True)
    instructions.write_text('Use PreviewPromptInjection for this Resident.\n')
    with tempfile.TemporaryDirectory(prefix='isa-resource-rpc-') as directory:
        socket=Path(directory)/'resource.sock'
        configure_runtime(signing_key_path=Path(str(Path(directory) / 'resource-rpc-signing.key')))
        monkeypatch.setattr(resource_server,'rpc_auth_required',lambda:True)
        from management_portal.resource_index_backend import ResourceIndexService
        from management_portal.resource_index_registries import CollaborationRegistryAdapter
        service=ResourceService(index_provider=ResourceIndexService(adapters=[CollaborationRegistryAdapter()]))
        rs=ResourceServiceServer(socket,service=service,publisher=FakePublisher())
        client=ResourceServiceClient(socket,timeout=.2)
        monkeypatch.setattr(_resource_client,'get_resource_service',lambda:client)
        # Observer delegates unchanged to the real Resource transaction.
        sync=service.sync_collaboration_resources
        observed=[]
        def observe(resources, **kwargs):
            observed.extend(item['descriptor']['resource_id'] for item in resources)
            return sync(resources, **kwargs)
        monkeypatch.setattr(service,'sync_collaboration_resources',observe)
        thread=None
        if resource_available:
            # Serve real signed RPC; exclude unrelated scheduler/index warmup.
            thread=threading.Thread(target=socketserver.BaseServer.serve_forever,args=(rs,.01),daemon=True)
            thread.start()
        else:
            # No listening endpoint, as when the deployment stopped Resource.
            rs.server_close()
            socket.unlink(missing_ok=True)
            # Bound only restart waiting; no RPC/content fallback is installed.
            exchange=client._exchange
            monkeypatch.setattr(client,'_exchange',lambda *a,**kw:exchange(*a,**kw,restart_wait=0))
        try:
            monkeypatch.setattr(sys,'argv',['society','--apply-isa-name-migration'])
            if not resource_available:
                with pytest.raises(CommittedProjectionError) as failure:
                    server.main()
                assert failure.value.details['domain_committed'] is True
                assert failure.value.details['recovery']=='projection_only'
                assert not observed
                assert len(catalog.get(created['lineage_id'])['function_blocks']) == len(before['function_blocks'])+1
                committed_revision=failure.value.details['committed_revision']
                # Resume only the committed projection through its owning API;
                # rerunning the normalized graph alone is not recovery evidence.
                rs=ResourceServiceServer(socket,service=service,publisher=FakePublisher())
                thread=threading.Thread(target=socketserver.BaseServer.serve_forever,args=(rs,.01),daemon=True)
                thread.start()
                _lineage_state._publish_lineage_resource_projection(created['lineage_id'],committed_revision)
                assert catalog.state_store.lineage_resource_projection.get(created['lineage_id'])['revision']==committed_revision
                assert family_resource in observed
                assert server.main()==0
                assert catalog.get(created['lineage_id'])['revision']==committed_revision
                assert 'GetPromptInjectionPreview' in instructions.read_text()
            else:
                assert server.main()==0
                after=catalog.get(created['lineage_id'])
                assert len(after['function_blocks']) == len(before['function_blocks'])+1
                assert family_resource in observed and created['lineage_id'] in observed
                assert service._collaboration.get(family_resource)['resource_id']==family_resource
                assert catalog.state_store.lineage_resource_projection.get(created['lineage_id'])['revision']==after['revision']
                assert 'GetPromptInjectionPreview' in instructions.read_text()
                assert 'PreviewPromptInjection' not in instructions.read_text()
        finally:
            if thread:
                rs.shutdown();thread.join(2);rs.server_close()
