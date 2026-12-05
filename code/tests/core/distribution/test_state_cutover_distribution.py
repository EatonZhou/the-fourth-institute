"""Release retries preserve their identity across the joint cutover."""
import psycopg
from psycopg.types.json import Jsonb

from scripts.migrations.state_cutover_distribution import migrate, verify
from tests.support.distribution_application_flows_test_support import distribution_target_dsn


def test_cutover_resolves_pending_saves(distribution_target_dsn):
    with psycopg.connect(distribution_target_dsn) as conn:
        migrate(conn)
        verify(conn)
        conn.execute('CREATE SCHEMA distribution')
        conn.execute('CREATE TABLE distribution.config_requests(actor text, request_key text, response jsonb)')
        conn.execute('CREATE TABLE distribution.page_preferences(actor text PRIMARY KEY, value jsonb)')
        conn.execute('CREATE SCHEMA workbenches')
        conn.execute('CREATE TABLE workbenches.apps(id text, native_entrypoint text, published int)')
        conn.execute('CREATE TABLE workbenches.preferences(actor text, app_id text, data jsonb)')
        conn.execute("INSERT INTO workbenches.apps VALUES ('active','development',1),('other',NULL,7)")
        for actor, app in (('draft','active'), ('uncertain','active'), ('unrelated','other')):
            conn.execute('INSERT INTO workbenches.preferences VALUES (%s,%s,%s)', (actor, app, Jsonb({
                'panels': {'packaging': {'draft': 9, 'release_ui': {'pending_config': {'payload': {'request_key': 'b'}}}},
                           'other': 'private'}
            })))
        for actor, pending in (
            ('saved', {'request_key': 'a'}),
            ('uncertain', {'request_key': 'b'}),
            ('edit', {'request_key': 'c', 'config_id': 'existing'}),
        ):
            conn.execute('INSERT INTO distribution.page_preferences VALUES (%s,%s)',
                         (actor, Jsonb({'draft': 7, 'release_ui': {'pending_config': {'payload': pending}}})))
        conn.execute('INSERT INTO distribution.config_requests VALUES (%s,%s,%s)',
                     ('saved', 'a', Jsonb({'config_id': 'recorded', 'name': 'First'})))
        migrate(conn)
        verify(conn)
        migrate(conn)
        rows = dict(conn.execute('SELECT actor,value FROM distribution.page_preferences'))
        assert set(rows) == {'draft', 'saved', 'uncertain', 'edit'}
        assert rows['draft']['draft'] == 9 and 'other' not in rows['draft']
        assert rows['uncertain']['draft'] == 7
        assert rows['saved']['release_ui'] == {'config': {'config_id': 'recorded', 'name': 'First'}, 'pending_config': None}
        config_ids = {rows[actor]['release_ui']['pending_config']['payload']['config_id'] for actor in ('draft', 'uncertain')}
        assert len(config_ids) == 2 and all(len(key) == 32 for key in config_ids)
        assert rows['edit']['release_ui']['pending_config']['payload']['config_id'] == 'existing'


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
    from management_common.state.registry import declarations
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
    from management_portal.distribution import tasks, team
    monkeypatch.setattr(team, 'release_team', lambda: {'responsible': 'fixture', 'supervisor': 'fixture'})
    dispatches = []
    monkeypatch.setattr(tasks, 'dispatch_pending', lambda run: dispatches.append(run['run_id']))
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
