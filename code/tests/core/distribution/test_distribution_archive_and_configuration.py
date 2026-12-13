"""Distribution archives and release recovery."""


def test_both_archive_paths_remove_local_data():
    from types import SimpleNamespace
    from management_common.state.registry import Table
    from management_portal.distribution.database import _portable_row

    rows = {
        ('agent', 'agents'): {'agent_id':'resident_a', 'current_message_id':'private'},
        ('agent', 'executions'): {'execution_id':'execution_a','subscription_native_link':{'cookie':'private'}},
        ('resident_context','residents'): {'resident_id':'resident_a','message_ids_json':['private'],'last_error':'private'},
        ('portal_changes','items'): {'key':'private'},
        ('portal_ui','conversation_states'): {'actor':'private'},
        ('resource_registry','deleted_identities'): {'title':'private'},
        ('society','blackboard_entries'): {'body':'private'},
        ('society','lineage_program_work'): {'collection':'event_sources','key':'event_source_a','payload':{'cursor':'private'}},
        ('article','build_settings'): {'compiler':'pdflatex','report_json':{'token':'private'}},
        ('custom','declared'): {'id':1,'title':'private'},
    }
    tables = {key: SimpleNamespace(columns=row.keys()) for key, row in rows.items()}
    from management_common.state.catalog import declarations
    policies = {tuple(t.name.split(".")): t for owner in declarations() for t in owner.tables}
    policies["custom", "declared"] = Table("custom.declared", "business", "keep", ("title",))
    tables["custom", "unknown"] = SimpleNamespace(columns=("id",))
    assert _portable_row(tables, policies, "custom", "unknown", {"id": 1}) is None
    assert _portable_row(tables, policies, "agent", "agents", rows["agent", "agents"]) == {"agent_id": "resident_a"}
    for (schema, name), row in rows.items():
        result = _portable_row(tables, policies, schema, name, row)
        assert 'private' not in str(result)
    assert _portable_row(tables, policies, 'society', 'lineage_program_work',
                         {'collection':'event_wires','payload':{}}) is None
    assert _portable_row(tables, policies, 'article','build_settings',{'compiler':None,'log':'private'}) is None


def test_seed_selector_preserves_shared_build_and_other_project():
    from scripts.tfi_seed_selection import LENIA_PROJECT, selection, inserts

    def version(app, projects):
        return ('INSERT INTO "workbenches"."versions" ("app_id","project_ids","build") '
                + "VALUES ('" + app + "','{" + projects + "}'::text[],'{\"artifact_hash\":\"shared\"}'::jsonb);")
    seed = '\n'.join([version('removed', LENIA_PROJECT), version('kept', LENIA_PROJECT + ',"Other,project"')])
    filtered, removed, paths = selection(seed, {'files':{'features':'features'}})
    assert 'removed' in removed and 'kept' not in removed
    assert [row['project_ids'] for _, _, _, row in inserts(filtered)] == [['Other,project']]
    assert 'features/projection_applications/shared' not in paths


def test_committed_configuration_recovers_lost_kernel_receipt(monkeypatch):
    from management_common.portal.database import portal_database
    from management_portal.distribution import resource_dependencies, store
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.kernel import InstructionKernel, OwnerBinding
    from management_portal.hatg.page_admission import PageAdmission, bind
    from management_portal.hatg.store import ExecutionStore
    from management_portal.workbench.native_page_isa import workbench, OBSERVED_OUTCOMES

    store.install()
    monkeypatch.setattr(resource_dependencies, 'freeze', lambda value: value)
    name = 'SaveReleaseConfiguration'
    declaration = instruction_catalog(scope="script")[name]
    receipts = ExecutionStore(portal_database(schema='distribution_test_receipts'))
    receipts.install()
    owner = OwnerBinding(declaration.owners[0], handlers={name: workbench}, observed_outcomes=OBSERVED_OUTCOMES)
    kernel = InstructionKernel(owner, store=receipts, catalog={name: declaration}, authorize=lambda *_: None)
    context = InstructionContext('reader', 'web')
    call = InstructionCall(name, {'config_id': 'client-id', 'name': 'Saved name', 'snapshot': {}},
                           idempotency_key='save-attempt')
    with bind(PageAdmission(call, context.caller, context.entry, 'session')):
        with monkeypatch.context() as interrupted:
            def lose_reply(*args, **kwargs):
                raise OSError('injected receipt write failure')
            interrupted.setattr(receipts, 'finish', lose_reply)
            failed = kernel.execute(call, context)
        assert failed.error['commit_state'] == 'unknown'
        replay = kernel.execute(call, context)
        assert replay.status == 'committed' and replay.instruction_id == failed.instruction_id
        assert replay.result == {'config_id': 'client-id', 'name': 'Saved name'}
        assert kernel.execute(call, context).result == replay.result
    assert store.ReleaseStore().get_config('client-id')['name'] == 'Saved name'
    from management_portal.distribution import service, team
    monkeypatch.setattr(team, 'release_team', lambda: {'responsible': 'fixture', 'supervisor': 'fixture'})
    dispatches = []
    monkeypatch.setattr(service, 'dispatch_pending', lambda run: dispatches.append(run['run_id']))
    run_name = 'StartReleaseRun'
    run_declaration = instruction_catalog(scope="script")[run_name]
    binding = OwnerBinding(run_declaration.owners[0], handlers={run_name: workbench}, observed_outcomes=OBSERVED_OUTCOMES)
    kernel = InstructionKernel(binding, store=receipts, catalog={run_name: run_declaration}, authorize=lambda *_: None)
    start = InstructionCall(run_name, {'request_key':'first-run','mode':'publish','config_id':'client-id'},
                            idempotency_key='first-run')
    with bind(PageAdmission(start, context.caller, context.entry, 'session')):
        accepted = kernel.execute(start, context)
        assert accepted.status == 'committed', accepted
        again = kernel.execute(start, context)
        assert again.result == accepted.result and again.replayed
    run_id = accepted.result['run_id']
    assert dispatches == [run_id] and store.ReleaseStore().get_run(run_id)['config_id'] == 'client-id'
