"""Published permission source installation and fail-closed runtime behavior.

:module: platform.core
"""
import copy
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from management_portal.permission_system.engine.store import Store
from management_portal.permission_system.par import PARPermissions
from management_portal.permission_system.scheme import repository
from management_portal.permission_system.scheme.compiler import SchemeError
from tests.core.permission_system.test_permission_installation import database, snapshot, seed


def test_empty_storage_needs_explicit_published_content(database, monkeypatch):
    store = Store(database)
    owner = PARPermissions(store)
    with pytest.raises(psycopg.errors.UndefinedTable):
        owner.current()
    store.install()
    with pytest.raises(RuntimeError, match='Install published'):
        owner.current()
    documents = repository.builtin_documents()
    with monkeypatch.context() as patch:
        patch.setattr(repository, 'builtin_documents', lambda: (_ for _ in ()).throw(AssertionError('disk read')))
        receipt = repository.install_published_builtins(documents, store=store)
        assert receipt['scheme_ids'] == ['default']
        before = snapshot(store)
        assert owner.current()[0].scheme_id == 'default'
        assert repository.Schemes(store).get('default')['rules'] == documents['default']
        assert snapshot(store) == before


def test_install_failure_rolls_back_and_retry_is_noop(database, monkeypatch):
    store = Store(database)
    seed(store)
    before = snapshot(store)
    documents = repository.builtin_documents()
    documents['default']['description'] = 'Published revision'
    execute = store.execute
    def fail(connection, statement, parameters=()):
        result = execute(connection, statement, parameters)
        if statement.startswith('INSERT INTO {s}.published_builtins'):
            raise RuntimeError('after content write')
        return result
    with monkeypatch.context() as patch:
        patch.setattr(store, 'execute', fail)
        with pytest.raises(RuntimeError, match='after content write'):
            repository.install_published_builtins(documents, store=store)
    assert snapshot(store) == before
    receipt = repository.install_published_builtins(documents, store=store)
    after = snapshot(store)
    assert {key: value for key, value in after.items() if key != 'published_builtins'} == {
        key: value for key, value in before.items() if key != 'published_builtins'}
    assert repository.install_published_builtins(documents, store=store) == receipt
    assert snapshot(store) == after
    assert repository.Schemes(store).get('default')['rules']['description'] == 'Published revision'


def test_invalid_or_incomplete_publication_never_changes_source(database):
    store = Store(database)
    seed(store)
    before = snapshot(store)
    invalid = repository.builtin_documents()
    invalid['default']['instructions'].pop('GetResident')
    with pytest.raises(SchemeError):
        repository.install_published_builtins(invalid, store=store)
    with pytest.raises(ValueError, match='require default'):
        repository.install_published_builtins({}, store=store)
    assert snapshot(store) == before


def test_same_publication_installers_converge(database):
    store = Store(database)
    store.install()
    documents = repository.builtin_documents()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: repository.install_published_builtins(documents, store=Store(database)), range(2)))
    assert results[0] == results[1]
    assert len(snapshot(store)['published_builtins']) == 1


def test_dirty_documents_and_decisions_do_not_change_generation_or_merge(database, monkeypatch):
    from management_portal.hatg.declarations import Fixed
    from management_portal.permission_system.facts import user_fact
    store = Store(database)
    schemes = seed(store)
    facts = [user_fact('reader')]
    owner = PARPermissions(store)
    owner.prepare_active(facts)
    original = snapshot(store)
    declared = repository.declared_decisions()
    dirty = {name: slots for name, slots in declared.items() if name != 'GetResident'}
    dirty['ReadResource'] = (Fixed(),)
    dirty['UnpublishedOperation'] = (Fixed(),)
    monkeypatch.setattr(repository, 'declared_decisions', lambda: dirty)
    monkeypatch.setattr(repository, 'declared_decision', dirty.get)
    monkeypatch.setattr(repository, 'builtin_documents', lambda: (_ for _ in ()).throw(AssertionError('disk read')))
    restarted = PARPermissions(Store(database))
    assert restarted.schemes.get('default')['rules'] == schemes.get('default')['rules']
    assert restarted.stale_builtin() == []
    assert restarted.follow_sources(lambda: facts) == {}
    assert snapshot(store) == original
    assert restarted.prepare_active(facts)['regenerate'] is False
    completed = snapshot(store)
    # Explicit completion always bumps the existing state version, even with no
    # new facts. Every source, node, entry, basis and merge remains identical.
    assert completed.pop('state')[0]['version'] == original['state'][0]['version'] + 1
    assert completed == {key: value for key, value in original.items() if key != 'state'}
    assert restarted.current()[0].source == owner.current()[0].source
    # A newly introduced or reshaped instruction cannot borrow the old shape,
    # even if ordinary engine entries otherwise permit its classification.
    for name in ('GetResident', 'ReadResource', 'UnpublishedOperation'):
        with pytest.raises(PermissionError, match='not published'):
            restarted._requests(restarted.current()[0], name, {}, caller='reader')
        assert list(restarted.permitted('reader', name, 'resource_id', ['anything'], batch=10)) == [('anything', False)]
        assert not restarted.allows_elements('reader', [(name, 'anything')])
        assert not restarted.passes('reader', name, {})


def test_jsonb_roundtrip_keeps_all_published_decision_shapes(database, monkeypatch):
    from management_portal.tools import tool_contracts

    store = Store(database)
    seed(store)
    owner = repository.Schemes(store)
    installed = repository.declared_decisions()
    class LookupOnly(dict):
        def items(self):
            pytest.fail("a single authorization must not enumerate the instruction catalog")
        def __iter__(self):
            pytest.fail("a single authorization must not enumerate the instruction catalog")

    catalog = LookupOnly(tool_contracts.permission_catalog())
    monkeypatch.setattr(tool_contracts, 'permission_catalog', lambda: catalog)
    for name, expected in installed.items():
        assert repository.declared_decision(name) == expected
        owner.require_current_declaration(name)
    del catalog['ApplyLineageChanges']
    assert repository.declared_decision('GetLineageChangesPreview') == catalog['GetLineageChangesPreview'].decides
    with pytest.raises(PermissionError, match='not published'):
        owner.require_current_declaration('ApplyLineageChanges')


def test_source_merge_failure_rolls_back_edits_and_retries(database, monkeypatch):
    from management_portal.permission_system.engine.model import Entry
    from management_portal.permission_system.facts import user_fact
    store = Store(database)
    seed(store)
    facts = [user_fact('reader')]
    owner = PARPermissions(store)
    owner.regenerate(facts, 'custom')
    with store.scoped('custom').transaction() as con:
        store.scoped('custom').add(con, [Entry('hand_edit', 'permit', 'reader', '@viewer', '@operations', disabled=True)])
    released = repository.builtin_documents()
    released['default']['entries'] = [row for row in released['default']['entries'] if row['id'] != 'everyone_manages_public']
    repository.install_published_builtins(released, store=store)
    restarted = PARPermissions(Store(database))
    before = snapshot(store)
    record = restarted.schemes.record_merge
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            record(*args, **kwargs)
            raise RuntimeError('merge audit failed')
        patch.setattr(restarted.schemes, 'record_merge', fail)
        report = restarted.follow_sources(lambda: facts)
        assert report['custom']['error'] == 'RuntimeError: merge audit failed'
    assert snapshot(store) == before
    report = restarted.follow_sources(lambda: facts)
    assert report['custom']['unrestored'] == []
    with store.scoped('custom').read() as con:
        assert store.scoped('custom').entries(con, where="entry_id='hand_edit'")[0].disabled
    assert restarted.follow_sources(lambda: facts) == {}
