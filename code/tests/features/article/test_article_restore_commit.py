"""Same-ID partial restoration uses owner transactions, not a new resource.

:module: workflow.article
:importance: P1

:feature-defaults: core
"""
from tests.support.article_restore_commit_test_support import SOURCE, USER, apply, world
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from management_common.state import deletions

from management_portal.features.article import restore_commit as restore
from management_portal.features.article import restore_decision as decision
from management_portal.features.article import restore_preview as preview
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.article_restore_evidence_test_support import ARTICLE, RESIDENT, ACTOR, SELECTOR







def test_missing_old_ledgers_partial_restore_atomic_and_idempotent(world):
    result = apply(world)
    assert result['resource_id'] == ARTICLE and result['mode'] == 'partial_restore'
    assert result['portal_url'] == '/resource/article?item=' + ARTICLE
    assert result['final_version_recovered'] is False
    assert world.destination.joinpath('old-source/main.tex').read_bytes() == b'old source'
    doc = world.registry.get('article', ARTICLE)
    audit = world.registry.get('article_restorations', ARTICLE)
    assert doc['created_at'] == '2026-11-09T19:50:30Z' and doc['title'] == 'Original'
    assert 'created_by' not in doc and doc['recovery']['original_author'] is None
    assert doc['primary_file'] == 'main.md'
    assert audit['registration_ledger']['retention_reason'] == 'unknown'
    assert audit['hatg_receipt']['retention_reason'] == 'unknown'
    assert apply(world) == result
    from management_common.directory.retention import RetentionStore
    from management_common.directory.paths import cleanup_location
    retention = RetentionStore()
    with retention.database.read() as conn:
        row = conn.execute(f'SELECT owner_id,eligible_at FROM {retention.table} WHERE location=%s',
                           (cleanup_location(world.destination),)).fetchone()
        assert row['owner_id'] == ARTICLE and row['eligible_at'] is None


def test_legacy_replay_returns_canonical_url_without_rewriting_audit(world):
    from management_portal.resources.directory.registrations import directory_writer
    result = apply(world)
    with directory_writer('article_restorations') as writer:
        audit = writer.get('article_restorations', ARTICLE)
        audit['result']['portal_url'] = '/article?article=' + ARTICLE
        writer.put('article_restorations', ARTICLE, audit)
    previous = world.registry.get('article_restorations', ARTICLE)
    replayed = apply(world)
    assert replayed['portal_url'] == '/resource/article?item=' + ARTICLE
    assert replayed == result
    assert world.registry.get('article_restorations', ARTICLE) == previous


def test_restoration_announces_supported_creation_once(world, monkeypatch):
    from management_portal import resources
    from management_portal.resources.changes import ResourceChange
    changes = []
    def notify(**arguments):
        changes.append(ResourceChange(**arguments))
    monkeypatch.setattr(resources, 'get_resource_service',
                        lambda: SimpleNamespace(notify_source_changed=notify))
    apply(world)
    apply(world)
    assert len(changes) == 1
    assert changes[0].kind == 'created'
    assert changes[0].resource_id == ARTICLE and changes[0].resource_type == 'article'


@pytest.mark.parametrize('fault', ['cache_only', 'pending', 'missing_cleanup_task', 'source', 'shared', 'deny', 'decision', 'forged', 'proposal', 'occupied'])
def test_conflicts_do_not_clear_deletion_record_or_publish(world, fault):
    if fault in {'cache_only', 'pending'}:
        with world.queue.database.transaction() as conn:
            from management_common.directory.dependencies import prepare_write
            world.queue.lock(conn)
            prepare_write(conn)
            if fault == 'cache_only':
                conn.execute(f"""UPDATE {world.queue.tasks} SET payload=jsonb_set(payload,'{{location}}',to_jsonb(%s::text)) WHERE task_id IN (SELECT cleanup_id FROM {world.queue.rows})""", (str(world.project / 'cache'),))
            else:
                conn.execute(f"""UPDATE {world.queue.tasks} SET state='queued',ended_at=NULL WHERE task_id IN (SELECT cleanup_id FROM {world.queue.rows})""")
    elif fault == 'missing_cleanup_task':
        from management_portal.resources.registration import task_table
        with world.registry.database.transaction() as conn:
            assert conn.execute(f'DELETE FROM {task_table()} WHERE kind=%s AND task_id=%s',
                                ('deletion-cleanup.resource', 'old-delete')).rowcount == 1
    elif fault == 'source':
        world.files['old-source/main.tex'] = b'changed recursive descendant'
    elif fault == 'shared':
        world.args['inheritance_digest'] = '0' * 64
    elif fault == 'deny':
        world.permissions.deny(ACTOR, ARTICLE, '@admin')
    elif fault == 'decision':
        world.messages['msg_2222']['content_parts'][0]['answers'][0]['answer'] = '不同意'
    elif fault == 'forged':
        world.messages['msg_2222']['origin']['sender']['kind'] = 'resident'
    elif fault == 'proposal':
        world.messages['msg_1111']['content_parts'][0]['text'] = '恢复旧稿'
    else:
        world.destination.mkdir(parents=True)
        (world.destination / 'unrelated').write_text('keep')
    with pytest.raises((ValueError, PermissionError, FileExistsError)):
        apply(world)
    assert world.registry.get('article', ARTICLE) is None
    assert world.registry.inspect_article_identity('article', ARTICLE)['status'] == 'deleted'
    assert not (world.destination / 'main.md').exists()
    if fault == 'occupied':
        assert (world.destination / 'unrelated').read_text() == 'keep'


def test_owner_commit_failure_reclaims_only_staged_files(world, monkeypatch):
    from management_portal.resources.registry_store import RegistryWriter
    original = RegistryWriter.restore_article
    def fail(*a, **kw):
        original(*a, **kw)
        raise RuntimeError('injected after registry switch')
    monkeypatch.setattr(RegistryWriter, 'restore_article', fail)
    with pytest.raises(RuntimeError, match='injected'):
        apply(world)
    assert world.registry.get('article', ARTICLE) is None
    assert world.registry.get('article_restorations', ARTICLE) is None
    assert not world.destination.exists()
    assert world.registry.inspect_article_identity('article', ARTICLE)['status'] == 'deleted'


def test_ordinary_creation_still_rejects_deletion_record(world):
    from management_portal.resources.creation import Creation
    with pytest.raises(KeyError):
        with Creation(ARTICLE, actor=ACTOR, payload={}, operation_id='ordinary').prepare([(world.destination, 'directory')]):
            pytest.fail('ordinary creation reused deleted identity')


@pytest.mark.parametrize('fault', ['source', 'prepared', 'symlink', 'decision', 'revocation', 'sharing', 'project_delete', 'cleanup'])
def test_final_owner_transaction_rechecks_preparation_changes(world, monkeypatch, fault):
    original = restore._ArticleRecoveryCreation.publish
    def change(creation, initialize):
        original(creation, initialize)
        if fault == 'source':
            world.files['old-source/main.tex'] = b'later edit'
        elif fault == 'prepared':
            (world.destination / 'old.pdf').write_bytes(b'replaced')
        elif fault == 'symlink':
            (world.destination / 'old.pdf').unlink()
            (world.destination / 'old.pdf').symlink_to(world.project / 'outside')
        elif fault == 'decision':
            world.messages['msg_2222']['content_parts'][0]['answers'][0]['answer'] = '不同意'
        elif fault == 'revocation':
            world.permissions.deny(ACTOR, ARTICLE, '@admin')
        elif fault == 'sharing':
            world.permissions.grant('other', 'Project', '@viewer')
        elif fault == 'project_delete':
            with world.registry.database.transaction() as conn:
                deletions.record(conn, 'project', 'Project', cause='project-delete', deleted_by=ACTOR)
        elif fault == 'cleanup':
            with world.queue.database.transaction() as conn:
                conn.execute(f"""UPDATE {world.queue.tasks} SET ended_at=ended_at + interval '1 second' WHERE task_id IN (SELECT cleanup_id FROM {world.queue.rows})""")
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'publish', change)
    with pytest.raises((ValueError, PermissionError, OSError, KeyError)):
        apply(world)
    assert world.registry.get('article', ARTICLE) is None
    assert not world.destination.exists()


def test_crash_after_publish_resumes_same_owned_operation(world, monkeypatch):
    original = restore._ArticleRecoveryCreation.publish
    class Crash(BaseException):
        pass
    def crash(creation, initialize):
        original(creation, initialize)
        raise Crash()
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'publish', crash)
    with pytest.raises(Crash):
        apply(world)
    inode = world.destination.stat().st_ino
    assert world.registry.get('article', ARTICLE) is None
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'publish', original)
    assert apply(world)['resource_id'] == ARTICLE
    assert world.destination.stat().st_ino == inode


def test_live_registration_and_wrong_operation_cannot_be_replaced(world):
    apply(world)
    from management_portal.resources.directory.registrations import directory_writer
    with pytest.raises(ValueError, match='Another restoration'):
        restore.restore(arguments=world.args, actor=ACTOR, service=world.service,
                        receipt_store=world.receipt, operation_id='another-operation')
    with directory_writer('article') as writer:
        document = writer.get('article', ARTICLE)
        document['title'] = 'Later legitimate edit'
        writer.put('article', ARTICLE, document)
    with pytest.raises(ValueError, match='changed'):
        apply(world)
    assert world.registry.get('article', ARTICLE)['title'] == 'Later legitimate edit'


@pytest.mark.parametrize('fault', ['input', 'receipt', 'ledger', 'history_denied'])
def test_independent_conflicts_and_history_authorization_still_block(world, monkeypatch, fault):
    if fault == 'input':
        world.page['items'][0]['content_sha256'] = 'b' * 64
    elif fault == 'receipt':
        world.receipt.get = lambda _: {'instruction': 'RegisterResource', 'status': 'failed'}
    elif fault == 'ledger':
        from management_portal.resources.registration import ResourceRegistrationStore
        store = ResourceRegistrationStore()
        fields = json.loads(world.page['items'][0]['input_text'])['arguments']['arguments']['fields']
        store.reserve('article', fields, actor=RESIDENT, operation_id='RegisterResource:original-registration',
                      allocate=lambda: ARTICLE)
        # Incomplete and not deleted is a conflict, not missing historical data.
    else:
        from management_portal.society_service.resident import deleted_history as resident_deleted_history
        def denied(*a, **kw):
            raise PermissionError('actual AMA history denied')
        monkeypatch.setattr(resident_deleted_history, 'read_history', denied)
    with pytest.raises((ValueError, PermissionError, RuntimeError)):
        apply(world)
    assert world.registry.get('article', ARTICLE) is None


def test_source_budget_and_hidden_or_symbolic_inputs_are_rejected(world):
    original = world.service.read_content
    for alteration in ({'truncated': True}, {'hidden_count': 1},
                       {'entries': [{'name': 'escape', 'kind': 'symlink'}]},
                       {'entries': [{'name': '../escape', 'kind': 'text'}]}):
        def read(*a, **kw):
            body, mime, result = original(*a, **kw)
            if result['target_kind'] == 'directory':
                body = json.dumps(json.loads(body) | alteration).encode()
            return body, mime, result
        world.service.read_content = read
        with pytest.raises(ValueError):
            apply(world)
    assert not world.destination.exists()


def test_concurrent_same_operation_replays_one_commit(world, monkeypatch):
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, Lock
    published, admitted, release = Event(), Event(), Event()
    lock = Lock()
    count = 0
    original_prepare = restore._ArticleRecoveryCreation.prepare
    original_publish = restore._ArticleRecoveryCreation.publish
    @contextmanager
    def prepare(creation, *a, **kw):
        nonlocal count
        with lock:
            count += 1
            number = count
        if number == 2:
            admitted.set()
        with original_prepare(creation, *a, **kw) as value:
            yield value
    def publish(creation, initialize):
        original_publish(creation, initialize)
        published.set()
        assert release.wait(8)
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'prepare', prepare)
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'publish', publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(contextvars.copy_context().run, apply, world)
        assert published.wait(8)
        second = pool.submit(contextvars.copy_context().run, apply, world)
        try:
            assert admitted.wait(8)
        finally:
            release.set()
        result = first.result(timeout=10)
        try:
            repeated = second.result(timeout=10)
        except RuntimeError as exc:
            # Creation's writer fence may refuse a still-active same-process
            # initializer. It must not abort that writer; a later retry reads
            # the one committed receipt.
            assert 'writer ownership is active or unknown' in str(exc)
            repeated = apply(world)
        assert result == repeated
    assert world.registry.get('article_restorations', ARTICLE)['result']['mode'] == 'partial_restore'


def test_after_restore_identity_delete_keeps_files_project_delete_removes(world):
    apply(world)
    from management_portal.resources.directory.registrations import unregister_identity, unregister_tree
    with world.registry.database.transaction() as connection:
        unregister_identity(RESIDENT, connection=connection, actor=ACTOR)
    assert world.destination.joinpath('main.md').is_file()
    # The directory owner still selects Project-owned Article roots for an
    # explicit Project deletion, including the new resource-owned retention.
    with world.registry.database.transaction() as connection:
        result = unregister_tree(roots=[world.project], owner_ids=['Project'], actor=ACTOR,
                                 preserve_resources=False, connection=connection)
    assert ARTICLE in str(result)
    assert world.registry.get('article', ARTICLE) is None


def test_operations_lineage_admin_does_not_replace_restore_resource_roles(permissions):
    operations = 'lineage_666666666666'
    permissions.place(Fact('project', 'Project'), Fact('resident', RESIDENT), Fact('resident', ACTOR),
                      Fact('article', ARTICLE, {'project': 'Project'}), Fact('workspace', SOURCE),
                      Fact('lineage', operations))
    args = {'article_id': ARTICLE, 'resident_id': RESIDENT, 'project_id': 'Project', 'source_address': SOURCE}
    permissions.grant(ACTOR, operations, '@admin')
    for check in (lambda: preview._authorize(ACTOR, args, SOURCE),
                  lambda: restore._authorize(args, ACTOR, SOURCE)):
        with pytest.raises(PermissionError):
            check()


@pytest.mark.parametrize('missing', ['article_id', 'resident_id', 'source_address', 'project_id'])
def test_restore_demands_each_resource_role(permissions, missing):
    permissions.place(Fact('project', 'Project'), Fact('resident', RESIDENT), Fact('resident', ACTOR),
                      Fact('article', ARTICLE, {'project': 'Project'}), Fact('workspace', SOURCE))
    args = {'article_id': ARTICLE, 'resident_id': RESIDENT, 'project_id': 'Project', 'source_address': SOURCE}
    roles = {'article_id': '@admin', 'resident_id': '@admin',
             'source_address': '@viewer', 'project_id': '@contributor'}
    for key, rid in args.items():
        if key != missing:
            permissions.grant(ACTOR, rid, roles[key])
    if missing != 'source_address':
        with pytest.raises(PermissionError):
            restore._authorize(args, ACTOR, SOURCE)
    # Builtin shared viewer rules can already satisfy source read; an exact
    # deny must override both those rules and an explicit role permit.
    permissions.grant(ACTOR, args[missing], roles[missing])
    restore._authorize(args, ACTOR, SOURCE)
    permissions.deny(ACTOR, args[missing], roles[missing])
    with pytest.raises(PermissionError):
        restore._authorize(args, ACTOR, SOURCE)


def test_existing_permanent_article_grant_not_silently_accepted(world):
    world.permissions.grant('unexpected-reader', ARTICLE, '@viewer')
    with pytest.raises(ValueError, match='direct Article permits'):
        apply(world)
    assert world.registry.get('article', ARTICLE) is None


def test_current_denies_are_preserved_and_no_creator_grant_is_minted(world):
    from management_portal import permission_system
    world.permissions.deny('blocked-reader', ARTICLE, '@viewer')
    sharing = restore.current_sharing(ACTOR, world.args)
    world.args['inheritance_digest'] = sharing['digest']
    tool = restore.read_tool_registration(article_id=ARTICLE, actor=ACTOR, **SELECTOR)
    scope = restore.scope_for(world.args, tool, sharing)
    world.messages['msg_1111']['content_parts'][0]['text'] = decision.proposal_text(scope)
    apply(world)
    rows = permission_system.manage('ListPermissionEntries',
        {'r': ARTICLE, 'r_scope': 'exact', 'temporary': False, 'limit': 256}, actor=ACTOR)['entries']
    assert any(row['p'] == 'blocked-reader' and row['effect'] == 'deny' for row in rows)
    assert not any(row['effect'] == 'permit' for row in rows)


def test_user_revocation_and_unlinked_yes_do_not_authorize_sharing(world):
    world.messages['msg_2222']['content_parts'] = [{'type': 'text', 'text': '同意'}]
    with pytest.raises(ValueError, match='explicitly approved'):
        apply(world)
    world.messages['msg_2222']['quote'] = {'message_id': 'msg_1111'}
    world.permissions.deny(USER, SOURCE, '@viewer')
    with pytest.raises(PermissionError, match='deciding User'):
        apply(world)


def test_replaced_destination_is_not_removed_by_failed_restore(world, monkeypatch):
    original = restore._ArticleRecoveryCreation.publish
    retained = world.project / 'original-owned-inode'
    def replace(creation, initialize):
        original(creation, initialize)
        world.destination.rename(retained)
        world.destination.mkdir()
        (world.destination / 'unrelated').write_text('do not delete')
    monkeypatch.setattr(restore._ArticleRecoveryCreation, 'publish', replace)
    with pytest.raises(RuntimeError, match='cleanup pending'):
        apply(world)
    assert (world.destination / 'unrelated').read_text() == 'do not delete'
    assert retained.joinpath('main.md').exists()
    assert world.registry.get('article', ARTICLE) is None
    with world.queue.database.read() as conn:
        assert conn.execute(f'SELECT 1 FROM {world.queue.reservations}').fetchone()


def test_decision_and_parameter_budgets(world):
    with pytest.raises(ValueError, match='selector'):
        apply(world, decision_message_id='msg_' + 'a' * 200)
    world.messages['msg_1111']['content_parts'][0]['text'] += 'x' * 65536
    with pytest.raises(ValueError, match='proposal'):
        apply(world)
    assert not world.destination.exists()
