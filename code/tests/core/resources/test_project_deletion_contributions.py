"""Feature-owned deletion effects replay the Project owner's frozen receipt.

:module: resource.service
:design: decision_4aa13bc21e8e

:feature: presentation
"""
from copy import deepcopy
from management_common import feature_contributions

import pytest

from management_portal.features import registry as portal_features; from management_portal.identity import presentation_store, presentation_project_deletion; from management_portal.resources import project_registry
from management_portal.resources import project_deletion_effects as effects
from management_portal.resources.registry_store import get_registry_store


@pytest.fixture
def favorites(monkeypatch):
    declared = portal_features.contributions('project.deletion_effects')
    assert ('presentation', presentation_project_deletion.PROJECT_DELETION_EFFECTS) in declared
    original = feature_contributions.contributions
    monkeypatch.setattr(feature_contributions, 'contributions',
                        lambda hook: () if hook == 'project.relations' else original(hook))
    # A Project name can be reused after deletion. These effects may consume
    # only saved identities, never rediscover the new Project's workbenches.
    monkeypatch.setattr(project_registry, 'project',
                        lambda *args: pytest.fail('deletion effect rediscovered a Project'))
    for actor in ('alice', 'bob'):
        for target in ('workbench_aaaaaaaaaaaa', 'workbench_bbbbbbbbbbbb', 'workbench_cccccccccccc'):
            presentation_store.set_favorite(actor, 'workbench', target, True)
        presentation_store.set_favorite(actor, 'paper', 'workbench_aaaaaaaaaaaa', True)
    return {
        'project_id': 'Reused', 'deleted_by': 'alice', 'deleted_at': '2026-09-01T00:00:00Z',
        'workbench_ids': ['workbench_aaaaaaaaaaaa', 'workbench_bbbbbbbbbbbb'],
        'effects': {'status': 'pending', 'attempts': 1,
                    'completed': {'permissions': None, 'avatar': None, 'index': None},
                    'errors': {'favorites': 'previous owner unavailable'}},
    }


def save(receipt):
    from management_common.state import deletions
    from management_common.tasks import store
    cause = 'old-generation'
    kind = deletions.cleanup_kind('SocietyService')
    with get_registry_store().database.transaction() as conn, deletions.operation('SocietyService', cause):
        effects.freeze(conn, 'Reused', {}, receipt, cause)
    # This task has already committed the old cursor set and failed its first attempt.
    with store.database().transaction() as conn:
        attempt = store.claim_one(conn, 'old-worker', kind, cause, owner_service='SocietyService', lease_seconds=60)
        assert store.finish(conn, attempt, delay=.001, progress={'effects': receipt['effects']['completed']},
                            error=receipt['effects']['errors'].get('favorites', ''))


def run(monkeypatch):
    from tests.support.project_deletion_test_support import finish_project_cleanup
    finish_project_cleanup('Reused', monkeypatch)
    return effects.status_for_actor('Reused', 'alice')


def test_contribution_previews_without_mutating_favorites(favorites):
    before = deepcopy(favorites)
    callback = presentation_project_deletion.PROJECT_DELETION_EFFECTS['favorites']
    assert callback(favorites, write=False) == favorites['workbench_ids']
    assert favorites == before
    for actor in ('alice', 'bob'):
        assert len(presentation_store.favorite_ids(actor, 'workbench')) == 3


def test_old_error_cursor_retries_partial_cleanup_from_frozen_ids(favorites, monkeypatch):
    original = presentation_store.forget_favorite_target
    failed = False
    def interrupted(surface, target):
        nonlocal failed
        if target == favorites['workbench_ids'][1] and not failed:
            failed = True
            raise OSError('preference owner unavailable')
        return original(surface, target)
    monkeypatch.setattr(presentation_store, 'forget_favorite_target', interrupted)
    save(favorites)
    with pytest.raises(OSError, match='preference owner unavailable'):
        run(monkeypatch)
    pending = effects.status_for_actor('Reused', 'alice')
    assert pending['effects']['status'] == 'pending'
    assert pending['effects']['errors'] == {'cleanup': 'preference owner unavailable'}
    assert 'favorites' not in pending['effects']['completed']
    assert presentation_store.favorite_ids('alice', 'workbench') == [
        'workbench_bbbbbbbbbbbb', 'workbench_cccccccccccc']
    finished = run(monkeypatch)
    assert finished['effects']['status'] == 'complete'
    assert finished['effects']['errors'] == {}
    assert finished['effects']['attempts'] == 3
    assert finished['effects']['completed']['favorites'] == favorites['workbench_ids']
    assert 'relation:presentation' not in finished['effects']['completed']
    for actor in ('alice', 'bob'):
        assert presentation_store.favorite_ids(actor, 'workbench') == ['workbench_cccccccccccc']
        assert presentation_store.favorite_ids(actor, 'paper') == ['workbench_aaaaaaaaaaaa']
    assert run(monkeypatch) == finished


def test_old_completed_cursor_is_not_applied_again(favorites, monkeypatch):
    favorites['effects']['completed']['favorites'] = None
    favorites['effects']['errors'] = {}
    save(favorites)
    monkeypatch.setattr(presentation_store, 'forget_favorite_target',
                        lambda *args: pytest.fail('completed effect was applied again'))
    result = run(monkeypatch)
    assert result['effects']['status'] == 'complete'
    assert result['effects']['completed']['favorites'] is None
    assert len(presentation_store.favorite_ids('alice', 'workbench')) == 3


def test_missing_feature_does_not_discard_its_saved_error(favorites, monkeypatch):
    save(favorites)
    original = feature_contributions.contributions
    monkeypatch.setattr(feature_contributions, 'contributions',
                        lambda hook: () if hook == 'project.deletion_effects' else original(hook))
    with pytest.raises(RuntimeError, match='Frozen project deletion effect unavailable: favorites'):
        run(monkeypatch)
    result = effects.status_for_actor('Reused', 'alice')
    assert result['effects']['status'] == 'pending'
    assert favorites['effects']['errors']['favorites'] in result['effects']['errors']['cleanup']
    assert len(presentation_store.favorite_ids('alice', 'workbench')) == 3
