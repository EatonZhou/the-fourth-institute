"""Creation cancellation through the real kernel and PAR engine, isolated DB only.

:module: platform.core
"""
import json

import pytest

from management_common.portal.database import portal_database
from management_common.lifetime_execution_lease import execution_lease
from management_portal.resources.creation import Creation, get_resource_creation
from management_portal.society_service.creation_intents import tasks, read_intent, CreationIntent
from management_portal.society_service.isa import build_kernel
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from tests.support.permission_test_support import Fact, enable

PARENT = 'lineage_aaaaaaaaaaaa'
FOREIGN = 'lineage_bbbbbbbbbbbb'
RESOURCE = 'resident_cccccccccccc'


@pytest.fixture
def world(monkeypatch):
    permissions = enable(monkeypatch)
    permissions.users('contributor', 'viewer', category='intern')
    permissions.place(Fact('project', 'Cancellation'),
        Fact('lineage', PARENT, {'project': 'Cancellation'}),
        Fact('lineage', FOREIGN, {'project': 'Cancellation'}))
    permissions.grant('contributor', PARENT, '@contributor')
    permissions.grant('contributor', FOREIGN, '@contributor')
    permissions.grant('viewer', PARENT, '@viewer')
    yield permissions
    from management_portal import permission_system
    permission_system.forget_implementation()


def allocate(tmp_path, *, complete=False):
    request = {'payload': {'lineage_id': PARENT}, 'lineage_node': {}}
    intent = CreationIntent('resident', 'original-caller', request, 'original-operation')
    creation = Creation(RESOURCE, actor='original-caller', payload=request, operation_id=intent.key)
    with intent.open(lambda: {'record': {'resident_id': RESOURCE}}):
        with creation.prepare([(tmp_path/'allocated', 'directory')]):
            creation.publish(lambda index, stage: (stage/'payload').write_text('owned contents'))
            if complete:
                with creation.db.transaction() as conn, creation.registration(conn):
                    intent.complete(conn)
    return creation


def call(name='CancelResourceCreation', actor='contributor', parent=PARENT, **arguments):
    return build_kernel().execute(InstructionCall(name, {'lineage_id': parent, 'resource_id': RESOURCE, **arguments}),
                                 InstructionContext(caller=actor, entry='web'))


def outcome(result):
    assert result.status == 'committed', result.error
    return result.result['creation']


def test_cancel_idempotent_and_original_replay_refused(world, tmp_path):
    creation = allocate(tmp_path)
    assert not outcome(call('GetResourceCreation'))['registered']
    first = outcome(call())
    assert first['cancelled'] and first['cleanup_complete'] and not first['errors']
    assert not (tmp_path/'allocated').exists()
    assert outcome(call()) == first
    intent = CreationIntent('resident', 'original-caller', creation.payload, 'original-operation')
    with pytest.raises(ValueError, match='cancelled'), intent.open(lambda: pytest.fail('reallocation')):
        pass
    with portal_database(schema='directory_lifecycle').read() as conn:
        row = read_intent(conn,intent.key)
    assert row['snapshot']['cancellation']['actor'] == 'contributor'


def test_kernel_rejects_viewer_and_forged_parent(world, tmp_path):
    allocate(tmp_path)
    denied = call(actor='viewer')
    assert denied.status == 'failed' and denied.error['code'] == 'instruction.forbidden'
    denied = call(parent=FOREIGN)
    assert denied.status == 'failed'
    assert (tmp_path/'allocated/payload').read_text() == 'owned contents'
    assert not get_resource_creation(RESOURCE)['aborted']


def test_committed_creation_refused(world, tmp_path):
    allocate(tmp_path, complete=True)
    denied = call()
    assert denied.status == 'failed'
    assert not get_resource_creation(RESOURCE)['aborted']
    assert (tmp_path/'allocated').exists()


@pytest.mark.parametrize('writer', ['active', 'unknown', 'missing'])
def test_writer_evidence_is_not_fabricated(world, tmp_path, writer):
    creation = allocate(tmp_path)
    from management_common.process.observation import process_identity
    receipt = {'ended': False, 'process': process_identity()} if writer == 'active' else {}
    row = get_resource_creation(RESOURCE)
    if writer == 'missing':
        row['artifacts'][0].pop('writer')
    else:
        row['artifacts'][0]['writer'] = receipt
    creation.db.write(lambda conn: conn.execute('UPDATE resource_creations SET artifacts=%s::jsonb WHERE resource_id=%s',
                                             (json.dumps(row['artifacts']), RESOURCE)))
    result = outcome(call())
    assert result['cancelled'] and not result['cleanup_complete'] and result['errors']
    assert get_resource_creation(RESOURCE)['artifacts'] == row['artifacts']
    assert (tmp_path/'allocated').exists()


def test_native_admission_refuses_even_ended_receipt(world, tmp_path):
    creation = allocate(tmp_path)
    with execution_lease(creation.key, namespace=creation.db.schema, blocking=False) as held:
        assert held
        result = outcome(call())
        assert result['cancelled'] and not result['cleanup_complete'] and result['errors']
    assert outcome(call())['cleanup_complete']


def test_foreign_inode_retained_and_pending_cleanup_retries(world, tmp_path):
    allocate(tmp_path)
    target = tmp_path/'allocated'
    target.rename(tmp_path/'original')
    target.mkdir()
    (target/'foreign').write_text('keep')
    result = outcome(call())
    assert result['cancelled'] and not result['cleanup_complete'] and result['errors']
    assert (target/'foreign').read_text() == 'keep'
    target.rename(tmp_path/'foreign')
    (tmp_path/'original').rename(target)
    result = outcome(call())
    assert result['cancelled'] and result['cleanup_complete'] and not result['errors']
    assert (tmp_path/'foreign/foreign').read_text() == 'keep'


def test_surviving_native_child_defers_cleanup(world, tmp_path):
    import subprocess
    from management_common.process.runtime import spawn_process
    creation = allocate(tmp_path)
    with execution_lease(creation.key, namespace=creation.db.schema, blocking=False) as held:
        assert held
        child = spawn_process(['/bin/cat'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        assert child.poll() is None
        result = outcome(call())
        assert result['cancelled'] and not result['cleanup_complete'] and result['errors']
        assert (tmp_path/'allocated/payload').read_text() == 'owned contents'
    finally:
        child.communicate(timeout=5)
    assert outcome(call())['cleanup_complete']


def test_pending_cancellation_fences_cached_intent_and_live_writer(world, tmp_path):
    request = {'payload': {'lineage_id': PARENT}, 'lineage_node': {}}
    intent = CreationIntent('resident', 'original-caller', request, 'original-operation')
    creation = Creation(RESOURCE, actor='original-caller', payload=request, operation_id=intent.key)
    with intent.open(lambda: {'record': {'resident_id': RESOURCE}}):
        with creation.prepare([(tmp_path/'allocated', 'directory')]):
            creation.publish(lambda index, stage: (stage/'payload').write_text('owned'))
            # The owner marks cancellation while this stack's writer is still
            # alive. No cleanup admission or fake ended receipt is obtained.
            from management_portal.resources.creation import cancel_resource_creation
            from management_portal.society_service.creation_intents import record_intent_cancellation
            result = cancel_resource_creation(RESOURCE, validate=lambda row, conn: None,
                record_cancellation=lambda row, conn: record_intent_cancellation(intent, 'contributor', conn))
            assert result['cancelled'] and not result['cleanup_complete'] and result['errors']
            with pytest.raises(RuntimeError, match='cancelled'):
                creation.assert_owned()
            with pytest.raises(RuntimeError, match='cancelled'):
                with creation.db.transaction() as conn, creation.registration(conn):
                    pytest.fail('Cancelled writer reached registration')
            intent.snapshot.pop('cancellation')
            with pytest.raises(ValueError, match='cancelled'):
                intent.save()
            with pytest.raises(ValueError, match='cancelled'):
                with creation.db.transaction() as conn:
                    intent.complete(conn)
            assert (tmp_path/'allocated/payload').read_text() == 'owned'
    assert outcome(call())['cleanup_complete']
