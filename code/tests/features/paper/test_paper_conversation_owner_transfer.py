"""Real isolated owner calls: association transfer preserves session and cwd.

:module: workflow.paper

:feature: workbench
"""
from tests.support.cross_owner_storage_test_support import owners, ACTOR
from tests.support.reader_ai_owner_chain_test_support import bind_paper, seed_legacy


def test_existing_resident_transfer_keeps_history_and_workspace(owners, monkeypatch):
    import tempfile
    from management_portal.features.paper import conversations as conversations; from management_portal.hatg import isa_client
    from management_portal.workbench import http
    monkeypatch.setattr(tempfile, 'tempdir', str(owners.root))

    native = bind_paper(owners, monkeypatch)
    scope = 'surface-chat:' + ACTOR + ':paper:paper:paper_0123456789ab'
    target = seed_legacy(owners, scope, migrate=False)
    owners.data.display_chat_message(target['resident_id'], {'message_id': 'msg_' + 'c' * 32,
        'role': 'user', 'author_id': ACTOR,
        'content_parts': [{'type': 'text', 'text': 'Retained pre-migration discussion'}]})
    history = isa_client.call(ACTOR, 'GetConversation', {'resident_id': target['resident_id']})['messages']
    assert history
    before = isa_client.call(ACTOR, 'GetResident', {'resident_id': target['resident_id']})['resident']
    from management_common.portal.database import portal_database
    from scripts.migrate_paper_history import migrate_conversations
    db = portal_database(schema='workbenches')
    import pytest
    from management_portal.features.paper.conversations import NAMESPACE, get_portal_ui_state_store
    from management_portal.workbench.service import get_service
    references = get_portal_ui_state_store()
    references.put(ACTOR, NAMESPACE, scope, {'resident_id': owners.resident_id})
    with pytest.raises(ValueError, match='Conflicting Paper association'), db.transaction() as conn:
        migrate_conversations(conn, 'workbench_030303030177', 2, 1)
    assert get_service().store.get('workbench_030303030177', ACTOR)['published_revision'] == 2
    references.remove(ACTOR, NAMESPACE, scope)
    for count in (1, 0):
        with db.transaction() as conn:
            assert migrate_conversations(conn, 'workbench_030303030177', 2, 1) == count
    assert native.lookup('paper', actor=ACTOR, resident_scope=scope) == target
    after = isa_client.call(ACTOR, 'GetResident', {'resident_id': target['resident_id']})['resident']
    assert after == before
    assert isa_client.call(ACTOR, 'GetConversation', {'resident_id': target['resident_id']})['messages'] == history


def test_preview_apply_and_repeat_five_conversations(owners, monkeypatch):
    import sys
    from management_portal.features.paper import conversations
    from management_portal.workbench.service import get_service
    from scripts import migrate_paper_history as migration

    native = bind_paper(owners, monkeypatch)
    app = 'workbench_030303030177'
    scopes = {'surface-chat:' + ACTOR + ':paper:collection:' + str(i): None for i in range(5)}
    for scope in scopes:
        scopes[scope] = seed_legacy(owners, scope, migrate=False)
    revision = get_service().store.get(app, ACTOR)['published_revision']
    args = ['migrate_paper_history', '--workbench', app, '--source-revision', str(revision),
            '--source-count', '5']
    monkeypatch.setattr(sys, 'argv', args)
    migration.main()
    assert get_service().store.get(app, ACTOR)['published_revision'] == revision
    for scope in scopes:
        assert not conversations.lookup(actor=ACTOR, scope=scope)
    monkeypatch.setattr(sys, 'argv', args + ['--apply'])
    migration.main()
    migration.main()
    assert get_service().store.get(app, ACTOR)['published_revision'] == revision + 1
    for scope, target in scopes.items():
        assert native.lookup('paper', actor=ACTOR, resident_scope=scope) == target
