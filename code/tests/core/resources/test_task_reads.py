from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from management_common.tasks import store
from management_portal.resources import task_reads
from management_portal.hatg.contracts import InstructionError


def test_task_history_checks_actor_or_readable_subject_on_every_page(monkeypatch):
    store.install()
    monkeypatch.setattr(task_reads.permission_system, 'permitted_ids',
                        lambda actor, ins, arg, ids: set(ids) & {'visible', 'deleted'})
    def references(ids, actor):
        return {'items': [{'status': 'missing'} if i == 'deleted' else
                          {'status': 'available', 'reference': {'resource_id': i}} for i in ids]}
    service = SimpleNamespace(references=references)
    def invocation(**arguments):
        return SimpleNamespace(caller='viewer', argument=arguments.get)
    ids = [('writer', 'visible'), ('writer', 'private'), ('viewer', 'deleted'), ('writer', 'deleted')]
    with store.database().transaction() as c:
        for i, (actor, subject) in enumerate(ids):
            store.enqueue(c, kind='paper-summary', task_id=str(i), actor=actor, subject=subject,
                          payload={'private_input': i}, deadline_at=datetime.now(timezone.utc)+timedelta(days=1))
    by_actor = task_reads.list_tasks(invocation(actor='writer'), service)
    assert [r['task_id'] for r in by_actor['items']] == ['0']
    assert 'payload' not in by_actor['items'][0]
    assert [r['task_id'] for r in task_reads.list_tasks(invocation(subject='deleted'), service)['items']] == ['2']
    assert task_reads.get(invocation(kind='paper-summary', task_id='2'), service)['task']['actor'] == 'viewer'
    with pytest.raises(InstructionError):
        task_reads.get(invocation(kind='paper-summary', task_id='1'), service)
    with store.database().transaction() as c:
        store.enqueue(c, kind='paper-assets', task_id='new', actor='writer', subject='visible', payload={})
    page = task_reads.list_tasks(invocation(subject='visible', limit=1), service)
    assert page['items'][0]['task_id'] == 'new'
    last = task_reads.list_tasks(invocation(subject='visible', limit=1, cursor=page['next_cursor']), service)
    assert [r['task_id'] for r in last['items']] == ['0']
    assert 'next_cursor' not in last
