"""Society creation interruption and ownership regressions on isolated PostgreSQL.

:module: platform.core
"""
from pathlib import Path

import pytest

from management_portal.resources.creation import creation_operation
from management_portal.society_service.lineage import lifecycle as lineage_lifecycle, state as lineage_state, resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import domain as resident_domain, registration_domain as resident_registration_domain, record_domain as resident_record_domain
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload


def test_lineage_interruption_recovers_original_identity(future_creation_store, monkeypatch):
    attempted = []

    def interrupted(previous, lineage, *args, **kwargs):
        attempted.append(lineage['lineage_id'])
        raise SystemExit('process interrupted after files')

    with creation_operation('lineage-interruption'):
        with monkeypatch.context() as patch:
            patch.setattr(lineage_state, '_persist_lineage_state', interrupted)
            with pytest.raises(SystemExit):
                lineage_lifecycle.create_lineage({'title': 'Recovery'}, 'sample_admin')
        recovered = lineage_lifecycle.create_lineage({'title': 'Recovery'}, 'sample_admin')
    assert recovered['lineage_id'] == attempted[0]


def test_member_creation_refuses_existing_user_directory(future_creation_store, monkeypatch):
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    resident_id = 'resident_0123456789ab'
    target = Path(parent['workspace_path']) / 'residents' / resident_id
    target.mkdir()
    (target / 'resident.md').write_text('user identity')
    (target / 'diary.md').write_text('user diary')
    monkeypatch.setattr(resident_registration_domain, 'unique_resident_id', lambda: resident_id)
    with pytest.raises(FileExistsError):
        lineage_resident_nodes.create_lineage_resident(parent['lineage_id'], _new_session_payload('Member'), 'sample_admin')
    assert sorted(p.name for p in target.iterdir()) == ['diary.md', 'resident.md']
    assert (target / 'resident.md').read_text() == 'user identity'
    assert resident_record_domain.find_resident(resident_id) is None


@pytest.mark.parametrize('member', [False, True])
def test_terminal_member_cas_failure_cancels_creation(future_creation_store, monkeypatch, member):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.resources.creation import get_resource_creation
    from management_common.portal.database import portal_database
    from management_portal.resources.workspace.store import get_workspace_store
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    attempted = []
    original = resident_record_domain.save_resident_record
    def conflict(record, *args, **kwargs):
        attempted.append(dict(record))
        original(record, *args, **kwargs)
        raise InstructionError('instruction.conflict', 'Lineage changed',
            details={'object_id': parent['lineage_id'], 'expected_version': 1, 'current_version': 2})
    def create():
        if member:
            return lineage_resident_nodes.create_lineage_resident(parent['lineage_id'],
                _new_session_payload('Failed member'), 'sample_admin')
        return resident_domain.register_resident(_new_session_payload('Failed root'), 'sample_admin')
    with creation_operation('terminal-member-cas'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_record_domain, 'save_resident_record', conflict)
            with pytest.raises(InstructionError, match='Lineage changed'):
                create()
        record = attempted[0]
        row = get_resource_creation(record['resident_id'])
        assert row['aborted'] and row['cleanup_complete']
        assert not resident_record_domain.resident_folder_path(record).exists()
        assert resident_record_domain.find_resident(record['resident_id']) is None
        assert not get_workspace_store().rows([record['owned_workspace_id']])
        with portal_database(schema='directory_lifecycle').read() as conn:
            assert not conn.execute('SELECT 1 FROM path_reservations WHERE operation_id=%s',
                                    (row['operation_id'],)).fetchone()
        with pytest.raises(ValueError, match='cancelled'):
            create()


@pytest.mark.parametrize('commit_state,retryable', [('unknown', False), ('not_committed', True)])
def test_nonterminal_member_failure_remains_recoverable(future_creation_store, monkeypatch, commit_state, retryable):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.resources.creation import get_resource_creation
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    attempted = []
    def fail(record, *args, **kwargs):
        attempted.append(dict(record))
        raise InstructionError('instruction.failed', 'Recoverable failure',
                               commit_state=commit_state, retryable=retryable)
    with creation_operation('recoverable-member-failure'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_registration_domain, '_commit_registration', fail)
            with pytest.raises(InstructionError):
                lineage_resident_nodes.create_lineage_resident(parent['lineage_id'],
                    _new_session_payload('Recover member'), 'sample_admin')
        record = attempted[0]
        assert not get_resource_creation(record['resident_id'])['aborted']
        assert resident_record_domain.resident_folder_path(record).exists()
        recovered = lineage_resident_nodes.create_lineage_resident(parent['lineage_id'],
            _new_session_payload('Recover member'), 'sample_admin')['resident']
        assert recovered['resident_id'] == record['resident_id']


def test_terminal_creation_cleanup_failure_is_durable(future_creation_store, monkeypatch):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.resources import creation
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    attempted = []
    def conflict(record, *args, **kwargs):
        attempted.append(dict(record))
        raise InstructionError('instruction.conflict', 'Lineage changed')
    with monkeypatch.context() as patch:
        patch.setattr(resident_registration_domain, '_commit_registration', conflict)
        patch.setattr(creation, '_remove_owned', lambda *args: (_ for _ in ()).throw(OSError('busy file')))
        with pytest.raises(InstructionError) as caught:
            lineage_resident_nodes.create_lineage_resident(parent['lineage_id'],
                _new_session_payload('Pending cleanup'), 'sample_admin')
    record = attempted[0]
    row = creation.get_resource_creation(record['resident_id'])
    assert row['aborted'] and not row['cleanup_complete']
    assert caught.value.details['creation_cleanup']['cancelled']
    assert 'busy file' in str(caught.value.details['creation_cleanup']['errors'])
    assert creation.finish_deleted_creations() == []
    assert creation.get_resource_creation(record['resident_id'])['cleanup_complete']
    assert not resident_record_domain.resident_folder_path(record).exists()


@pytest.mark.parametrize('member', [False, True])
def test_plain_business_failure_cancels_published_directory(future_creation_store, monkeypatch, member):
    from management_portal.resources.creation import get_resource_creation
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    identity = 'resident_0123456789ab'
    monkeypatch.setattr(resident_registration_domain, 'unique_resident_id', lambda: identity)
    payload = {**_new_session_payload('Invalid fork'), 'initialize_from_source': True}
    with pytest.raises(ValueError, match='requires source_resident_id'):
        if member:
            lineage_resident_nodes.create_lineage_resident(parent['lineage_id'], payload, 'sample_admin')
        else:
            resident_domain.register_resident(payload, 'sample_admin')
    row = get_resource_creation(identity)
    assert row['aborted'] and row['cleanup_complete']
    from management_common.directory.paths import cleanup_path
    assert all(not cleanup_path(a['path']).exists() for a in row['artifacts'])


@pytest.mark.parametrize('explicit_key', [False, True, 'retry'])
def test_outbox_requests_review_when_cancellation_was_not_persisted(future_creation_store, monkeypatch, explicit_key):
    from management_portal.society_service.resident.lifecycle import table
    from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
    from management_portal.society_service.isa import build_kernel
    from management_portal.society_service.creation_intents import CreationIntent, resident_creation_intent
    from management_portal.resources.creation import get_resource_creation
    from management_portal.society_service.resident.lifecycle_steps_domain import apply_resident_lifecycle_step
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    attempted = []
    def conflict(record, *args, **kwargs):
        attempted.append(dict(record))
        raise InstructionError('instruction.conflict', 'Lineage changed')
    save = CreationIntent.save
    def unavailable(intent):
        if intent.snapshot.get('cancellation_requested'):
            raise RuntimeError('database unavailable before cancellation')
        return save(intent)
    kernel = build_kernel()
    if explicit_key:
        # Service callers can freeze a creation key below the public ISA boundary.
        create_member = lineage_resident_nodes.create_lineage_resident
        def create_with_key(lineage_id, payload, actor):
            return create_member(lineage_id, {**payload, 'creation_key': 'fixed-request'}, actor)
        monkeypatch.setattr(lineage_resident_nodes, 'create_lineage_resident', create_with_key)
    call = InstructionCall('CreateResident', {
        'lineage_id': parent['lineage_id'], 'provider': 'codex', 'title': 'Failed via kernel'})
    context = InstructionContext(caller='sample_admin', entry='web')
    if explicit_key == 'retry':
        def retryable(record, *args, **kwargs):
            attempted.append(dict(record))
            raise InstructionError('instruction.conflict', 'Retry original allocation', retryable=True)
        with monkeypatch.context() as patch:
            patch.setattr(resident_registration_domain, '_commit_registration', retryable)
            prior = kernel.execute(call, context)
        assert prior.status == 'failed' and prior.error['retryable']
    with monkeypatch.context() as patch:
        patch.setattr(resident_registration_domain, '_commit_registration', conflict)
        patch.setattr(CreationIntent, 'save', unavailable)
        result = kernel.execute(call, context)
    assert result.status == 'failed' and result.error['code'] == 'instruction.conflict', result.error
    if explicit_key == 'retry':
        assert len(attempted) == 2 and attempted[0]['resident_id'] == attempted[1]['resident_id']
    record = attempted[-1]
    assert not get_resource_creation(record['resident_id'])['aborted']
    with resident_creation_intent(record['resident_id']) as intent:
        assert not intent.snapshot.get('cancellation_requested')
        key = intent.key
    # The HATG receipt may already have expired. Only the creation owner's
    # durable outcome can authorize removing its files or releasing its claims.
    operations = resident_record_domain.lifecycle_operations()
    operations.run(key, apply_resident_lifecycle_step)
    row = get_resource_creation(record['resident_id'])
    assert not row['aborted']
    assert resident_record_domain.resident_folder_path(record).exists()
    assert operations.pending(record['resident_id'])
    assert key not in operations.ready()
    with operations.store.database.read() as conn:
        evidence = conn.execute(f"SELECT last_error FROM {table()} WHERE kind='society.registration_compensation' AND task_id=%s", (key,)).fetchone()
    assert 'manual review' in evidence['last_error']


def test_terminal_failure_after_intent_completion_uses_rollback_snapshot(future_creation_store, monkeypatch):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.society_service.creation_intents import CreationIntent, resident_creation_intent
    from management_portal.resources.creation import get_resource_creation
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin')
    identity = 'resident_0123456789ab'
    monkeypatch.setattr(resident_registration_domain, 'unique_resident_id', lambda: identity)
    complete = CreationIntent.complete
    def fail_after_completion(intent, connection):
        complete(intent, connection)
        raise InstructionError('instruction.conflict', 'Failure before commit')
    monkeypatch.setattr(CreationIntent, 'complete', fail_after_completion)
    with pytest.raises(InstructionError):
        lineage_resident_nodes.create_lineage_resident(parent['lineage_id'],
            _new_session_payload('Rolled back'), 'sample_admin')
    row = get_resource_creation(identity)
    assert row['aborted'] and row['cleanup_complete'] and not row['completed']
    with resident_creation_intent(identity) as intent:
        assert not intent.snapshot.get('completed')
        assert intent.snapshot['cancellation']


@pytest.mark.parametrize('member', [False, True])
def test_resident_recovers_published_files_after_transaction_failure(future_creation_store, monkeypatch, member):
    from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service import state_store; from management_portal.society_service.lineage import aggregate as lineage_aggregate
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    parent = resident_domain.register_resident(_new_session_payload('Parent'), 'sample_admin') if member else None
    payload = _new_session_payload('Recover original Resident')
    scope_store = LifecycleStore()
    scope = scope_store.open('creation-test', actor='sample_admin', run_id='run-creation', case_id='recover')
    def create():
        if parent:
            return lineage_resident_nodes.create_lineage_resident(parent['lineage_id'], payload, 'sample_admin')['resident']
        return resident_domain.register_resident(payload, 'sample_admin')
    attempts = []
    original = resident_record_domain.save_resident_record
    def fail(record, **kwargs):
        attempts.append(dict(record))
        original(record, **kwargs)
        raise RuntimeError('database commit interrupted')
    with lifecycle_scope(scope, actor='sample_admin'), creation_operation('resident-crash'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_record_domain, 'save_resident_record', fail)
            with pytest.raises(RuntimeError, match='database commit'):
                create()
        attempted = attempts[0]
        folder = resident_record_domain.resident_folder_path(attempted)
        assert folder.is_dir()
        (folder / 'resident.md').write_text('user edited identity')
        (folder / 'diary.md').write_text('user diary')
        # Workspace and Resident lifecycle allocations roll back together.
        assert scope_store.pending(scope) == []
        assert resident_record_domain.find_resident(attempted['resident_id']) is None
        # Reconstruct the owner and intent stores, retaining only PostgreSQL/files.
        monkeypatch.setattr(state_store, '_STORE', state_store.LineageDataStore())
        monkeypatch.setattr(resident_catalog, '_CATALOGS', {})
        recovered = create()
        assert recovered['resident_id'] == attempted['resident_id']
        assert recovered['lineage_id'] == attempted['lineage_id']
        assert (folder / 'resident.md').read_text() == 'user edited identity'
        assert (folder / 'diary.md').read_text() == 'user diary'
        allocated = set(scope_store.pending(scope))
        assert recovered['resident_id'] in allocated
        assert recovered['owned_workspace_id'] in allocated
        assert (recovered['lineage_id'] in allocated) == (not member)
        assert create()['resident_id'] == recovered['resident_id']


def test_unfinished_creation_cannot_change_scope(future_creation_store, monkeypatch):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    store = LifecycleStore()
    first = store.open('one', actor='sample_admin', run_id='run-one', case_id='case')
    second = store.open('two', actor='sample_admin', run_id='run-two', case_id='case')
    with lifecycle_scope(first, actor='sample_admin'), creation_operation('scope-owner'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_record_domain, 'save_resident_record', lambda *_, **kwargs: (_ for _ in ()).throw(RuntimeError('stop')))
            with pytest.raises(RuntimeError, match='stop'):
                resident_domain.register_resident(_new_session_payload('Scope'), 'sample_admin')
    with lifecycle_scope(second, actor='sample_admin'), creation_operation('scope-owner'):
        with pytest.raises(ValueError, match='another resource lifecycle'):
            resident_domain.register_resident(_new_session_payload('Scope'), 'sample_admin')


def test_completed_creation_does_not_resurrect_deleted_resident(future_creation_store):
    from tests.support.resident_creation_test_support import _delete_member
    with creation_operation('deleted-resident'):
        record = resident_domain.register_resident(_new_session_payload('Deleted'), 'sample_admin')
        _delete_member(record['resident_id'])
        with pytest.raises(KeyError):
            resident_domain.register_resident(_new_session_payload('Deleted'), 'sample_admin')


def test_identical_independent_requests_allocate_independent_identities(future_creation_store):
    payload = _new_session_payload('Same payload')
    first = resident_domain.register_resident(payload, 'sample_admin')
    second = resident_domain.register_resident(payload, 'sample_admin')
    assert first['resident_id'] != second['resident_id']
    assert first['lineage_id'] != second['lineage_id']


def test_rpc_envelope_preserves_creation_identity_scope_and_real_signatures(future_creation_store, monkeypatch):
    import contextvars
    import json
    from types import SimpleNamespace
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from management_portal.society_service.server import SocietyServiceServer, _bind_domain_call
    from management_portal.society_service.transport import SocietyServiceClient
    server = SocietyServiceServer.__new__(SocietyServiceServer)
    server.read_pool = SimpleNamespace(workers=0)
    server._finish_changes = lambda _changes: None
    wire = []
    def request(_self, method, params):
        assert method == 'domain.call'
        params = json.loads(json.dumps(params))
        wire.append(params)
        return contextvars.Context().run(server._domain_call, params)
    monkeypatch.setattr(SocietyServiceClient, '_request', request)
    store = LifecycleStore()
    scope = store.open('rpc', actor='sample_admin', run_id='run-rpc', case_id='rpc')
    parent = resident_domain.register_resident(_new_session_payload('RPC parent'), 'sample_admin')
    with lifecycle_scope(scope, actor='sample_admin'), creation_operation('rpc-resident'):
        first = SocietyServiceClient('/unused-test-socket').lineage.create_lineage_resident(parent['lineage_id'], _new_session_payload('RPC'), 'sample_admin')['resident']
        again = SocietyServiceClient('/unused-test-socket').lineage.create_lineage_resident(parent['lineage_id'], _new_session_payload('RPC'), 'sample_admin')['resident']
        projection = SocietyServiceClient('/unused-test-socket').resident.get_resident_resource_projection(first['resident_id'])
        assert projection['resource_id'] == first['resident_id']
    assert first['resident_id'] == again['resident_id']
    assert first['resident_id'] in store.pending(scope)
    assert wire[0]['resource_lifecycle_id'] == scope
    assert wire[0]['creation_operation_id'] == 'rpc-resident'
    assert wire[0]['kwargs'] == {}
    _bind_domain_call('lineage', 'create_lineage_resident',
                      [parent['lineage_id'], _new_session_payload('RPC'), 'sample_admin'], {})
    _bind_domain_call('lineage', 'ensure_personal_ama', ['sample_admin', 'sample_admin'], {})


def test_replaced_published_directory_is_never_adopted_or_cleaned(future_creation_store, monkeypatch):
    from management_portal.society_service.resident import lifecycle_steps_domain as resident_lifecycle_steps_domain
    attempted = []
    def fail(record, **kwargs):
        attempted.append(dict(record))
        raise RuntimeError('commit interrupted')
    payload = _new_session_payload('Replaced')
    with creation_operation('replaced'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_record_domain, 'save_resident_record', fail)
            with pytest.raises(RuntimeError, match='commit interrupted'):
                resident_domain.register_resident(payload, 'sample_admin')
        original = Path(attempted[0]['workspace_path'])
        original.rename(original.with_name(original.name + '-moved-by-user'))
        original.mkdir()
        (original / 'user.txt').write_text('keep')
        with pytest.raises(FileExistsError, match='replaced'):
            resident_domain.register_resident(payload, 'sample_admin')
        operations = resident_record_domain.lifecycle_operations()
        for key in operations.ready():
            operations.run(key, resident_lifecycle_steps_domain.apply_resident_lifecycle_step)
        assert list(original.iterdir()) == [original / 'user.txt']
        assert (original / 'user.txt').read_text() == 'keep'


def test_lineage_empty_position_and_completed_read_preserve_user_files(future_creation_store):
    with creation_operation('lineage-files'):
        lineage = lineage_lifecycle.create_lineage({'title': 'Files'}, 'sample_admin')
        folder = lineage_state._lineage_dir(lineage['lineage_id'])
        (folder / 'LINEAGE.md').write_text('user content')
        replay = lineage_lifecycle.create_lineage({'title': 'Files'}, 'sample_admin')
        assert replay['lineage_id'] == lineage['lineage_id']
        assert (folder / 'LINEAGE.md').read_text() == 'user content'


def test_lineage_refuses_existing_user_directory(future_creation_store, monkeypatch):
    from management_portal.identity import resource_ids as identity_contract; from management_portal.society_service.lineage import storage as lineage_storage
    identity = 'lineage_0123456789ab'
    folder = lineage_storage.lineages_root() / identity
    folder.mkdir(parents=True)
    (folder / 'README.md').write_text('user data')
    monkeypatch.setattr(identity_contract, 'creation_candidate_id', lambda *_: identity)
    with pytest.raises(FileExistsError):
        lineage_lifecycle.create_lineage({'title': 'Collision'}, 'sample_admin')
    assert list(folder.iterdir()) == [folder / 'README.md']
    assert (folder / 'README.md').read_text() == 'user data'


def test_fork_recovers_published_files_and_frozen_identity(future_creation_store, monkeypatch):
    from tests.support.resident_creation_test_support import _append_conversation_turn
    source = resident_domain.register_resident(_new_session_payload('Fork source'), 'sample_admin')
    _append_conversation_turn(source['resident_id'], 0)
    attempted = []
    save = resident_record_domain.save_resident_record
    class ForkInterrupted(BaseException):
        """Simulate losing the process before registration can handle an error."""

    def fail(record, **kwargs):
        if record['resident_id'] != source['resident_id']:
            attempted.append(dict(record))
            save(record, **kwargs)
            raise ForkInterrupted('fork commit interrupted')
        return save(record, **kwargs)
    with creation_operation('fork-recovery'):
        with monkeypatch.context() as patch:
            patch.setattr(resident_record_domain, 'save_resident_record', fail)
            with pytest.raises(ForkInterrupted, match='fork commit'):
                resident_domain.create_resident_full_context_fork(source['resident_id'], 'sample_admin')
        folder = resident_record_domain.resident_folder_path(attempted[0])
        assert (folder / 'resident.md').is_file()
        (folder / 'resident.md').write_text('edited after interruption')
        recovered = resident_domain.create_resident_full_context_fork(source['resident_id'], 'sample_admin')
        assert recovered['resident_id'] == attempted[0]['resident_id']
        assert (folder / 'resident.md').read_text() == 'edited after interruption'
        assert resident_domain.create_resident_full_context_fork(source['resident_id'], 'sample_admin')['resident_id'] == recovered['resident_id']


def test_fork_without_resource_journal_stops_once_writer_releases(future_creation_store):
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service.creation_intents import CreationIntent, FORK_TASK, check_creation_deadline
    from management_portal.society_service.state_store import get_lineage_data_store
    from management_portal.resources.creation import get_resource_creation

    rid = "resident_ce0000000011"
    get_lineage_data_store()
    with pytest.raises(KeyError):
        get_resource_creation(rid)
    store.install()
    intent = CreationIntent("create_resident_full_context_fork", "sample_admin", {"title": "fork"}, "absent-journal")
    with intent.open(lambda: {"resident_id": rid}):
        with store.database().transaction() as conn:
            job = store.claim_one(conn, "first", FORK_TASK, intent.key, owner_service="SocietyService", lease_seconds=60)
        with attempt_scope(job):
            check_creation_deadline(intent.key, {})
        with store.database().transaction() as conn:
            current = store.read_task(conn, FORK_TASK, intent.key)
            assert current["state"] == "queued" and "writer" in current["last_error"]
            conn.execute(f"UPDATE {store.schema()}.tasks SET next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                         (FORK_TASK, intent.key))
    with store.database().transaction() as conn:
        new = store.claim_one(conn, "second", FORK_TASK, intent.key, owner_service="SocietyService", lease_seconds=60)
    with attempt_scope(job):
        check_creation_deadline(intent.key, {})
    intent.refresh()
    assert "expiry_review" not in intent.snapshot
    with attempt_scope(new):
        check_creation_deadline(intent.key, {})
    with store.database().read() as conn:
        current = store.read_task(conn, FORK_TASK, intent.key)
        assert current["state"] == "queued" and "awaits directory preparation" in current["last_error"]
    from management_portal.society_service.creation_intents import expire_creation_deadline
    expire_creation_deadline(intent.key, {}, "deadline reached")
    intent.refresh()
    assert "owner review required" in intent.snapshot["expiry_review"]
    assert intent.snapshot["resident_id"] == rid
    with pytest.raises(KeyError):
        get_resource_creation(rid)
