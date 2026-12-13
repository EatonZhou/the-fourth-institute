"""Deletion completion is readable without resurrecting removed permissions.

:module: workflow.project
:design: decision_4648f7fa3295
"""
from management_common.state import deletions
from management_common.tasks import store as tasks
from management_common.tasks.kinds import cleanup_kind

import pytest

from management_portal.resources import project_registry
from management_portal.resources import project_deletion_effects as effects, project_deletion_plan


def seed_receipt(state):
    cause = "status-fixture"
    kind = cleanup_kind("SocietyService")
    facts = {"project_id": "sample", "deleted_by": "owner", "deleted_at": "original-time"}
    with effects.get_registry_store().database.transaction() as conn:
        deletions.record(conn, "project", "sample", deleted_by="owner", cause=cause)
        tasks.enqueue(conn, kind=kind, task_id=cause, actor="owner", subject="sample", payload={"project": facts})
        attempt = tasks.claim_one(conn, "fixture", kind, cause, owner_service="SocietyService", lease_seconds=60)
        assert attempt is not None
        if state == "complete":
            assert tasks.finish(conn, attempt)


@pytest.mark.parametrize('state', ['complete', 'pending'])
def test_original_deleter_observes_real_effect_status_without_running_effects(monkeypatch, state):
    """The receipt observes completed and pending effects; it performs no deletion.

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    seed_receipt(state)
    monkeypatch.setattr(project_deletion_plan, 'deletion_effects', lambda: pytest.fail('read must not retry effects'))
    result = effects.status_for_actor('sample', 'owner')
    assert result == {'project_id': 'sample', 'registration_status': 'unregistered',
                      'deleted_at': 'original-time', 'deleted_by': 'owner',
                      'effects': {'status': state, 'attempts': 1, 'completed': {}, 'errors': {}}}


@pytest.mark.parametrize('actor,registered,has_receipt', [('other', False, True), ('', False, True),
                                                      ('owner', True, True), ('owner', False, False)])
def test_other_actor_missing_receipt_and_reused_project_name_cannot_confirm_deletion(monkeypatch, actor, registered, has_receipt):
    """An old audit cannot disclose another actor's data or retire a new Project.

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    if has_receipt:
        seed_receipt("complete")
    if registered:
        from tests.support.registry_support import write_projects
        write_projects({'projects': [{'id': 'sample'}]})
    with pytest.raises(KeyError):
        effects.status_for_actor('sample', actor)
