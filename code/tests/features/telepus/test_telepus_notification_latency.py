"""Timed isolated Mailbox/iLink fixtures; no live messages or user credentials.

:module: workbench.notifications
"""
import time
from contextlib import nullcontext
from copy import deepcopy
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from management_portal.features.telepus.refresh_service import NotificationScheduler
from management_portal.features.telepus.weixin_format import notification_text
from tests.support.telepus_notifications_test_support import reminder, mention, enable, scan_or_retry  # noqa: F401
from tests.support.telepus_weixin_test_support import bridge  # noqa: F401
from tests.support.telepus_bridge_support import ACTOR, telepus_schema  # noqa: F401


@pytest.mark.parametrize('summary', [True, False])
def test_reminders_have_no_links_even_in_source_excerpt(summary):
    text = notification_text([dict(category='mention', title='群 https://portal.example',
        author='[成员](https://example.com)', excerpt='请看 [报告](/report) https://report.example/x',
        url='https://portal.example/lineage')], summary=summary)
    assert 'http' not in text.lower() and '/report' not in text
    assert '成员' in text and '报告' in text and '请看' in text


def test_new_mention_long_watch_wakes_sender_within_five_seconds(reminder, monkeypatch):
    r = reminder
    r.notices.clock = time.time
    enable(r, mention=True)
    listening, changed, sent = Event(), Event(), Event()
    timeouts, mailbox_reads = [], []
    original_call = r.portal.call
    created = [0.0]

    def watch(actor, instruction, arguments):
        timeouts.append(arguments['timeout_seconds'])
        listening.set()
        if changed.wait(2):
            changed.clear()
            return [dict(cursor='new-event', keys=['changed'])]
        return [dict(cursor='new-event', keys=[])]

    def read(actor, instruction, arguments):
        time.sleep(.02)  # Explicit, repeatable simulated API latency.
        result = original_call(actor, instruction, arguments)
        if instruction == 'GetMailbox':
            mailbox_reads.append(time.time())
        return result

    from management_portal.features.telepus.weixin_client import WeixinClient
    def transport(url, method, headers, body, timeout):
        if url.endswith('/sendmessage'):
            time.sleep(.02)
        return r.server(url, method, headers, body, timeout)
    monkeypatch.setattr(r.adapter, 'client_factory', lambda account: WeixinClient(account, transport=transport))

    monkeypatch.setattr(r.portal, 'first_batch', watch)
    monkeypatch.setattr(r.portal, 'call', read)
    # Observe the real delivery boundary in the fixture, not a production metric write.
    original_sent = r.notices.sent
    def delivered(group, external_id):
        original_sent(group, external_id)
        sent.set()
    monkeypatch.setattr(r.notices, 'sent', delivered)
    scheduler = NotificationScheduler(r.adapter)
    scheduler.start()
    try:
        assert listening.wait(2)
        created[0] = time.time()
        r.box['items'] = [mention('new')]
        changed.set()
        assert sent.wait(5), 'long-watch notification did not reach the simulated sender'
        assert time.time() - created[0] < 5
        assert timeouts[0] == 25
        assert len(r.server.sent) == 1
        assert len(mailbox_reads) == 1, 'discovery snapshot must be reused by the immediate sender'
        with r.notices.router.connect() as c:
            assert c.execute("SELECT to_regclass(current_schema() || '.audit_events')").fetchone()[0] is None
    finally:
        scheduler.close()
        changed.set()
        scheduler.manager.join(2)
        for worker in scheduler.workers.values():
            worker.join(2)


def test_more_than_eight_users_watch_concurrently_and_relisten():
    entered, release, done = Event(), Event(), Event()
    mutex = Lock()
    calls, flushed = {}, []
    users = [f'user{i}' for i in range(12)]
    def scan(actor, *, on_pending):
        with mutex:
            calls[actor] = calls.get(actor, 0) + 1
            if len(calls) == len(users):
                entered.set()
            if all(calls.get(user, 0) >= 2 for user in users):
                done.set()
        release.wait(2)
        on_pending(actor)
        return .01
    adapter = SimpleNamespace(store=SimpleNamespace(
        router=SimpleNamespace(_dsn="test", schema="telepus"), active_actors=lambda: users,
        lock=lambda actor, *, blocking: nullcontext(True)), flush=lambda actor: flushed.append(actor),
        notifications=SimpleNamespace(preferences=lambda actor: {'mention': True}, scan=scan))
    scheduler = NotificationScheduler(adapter)
    from unittest.mock import patch
    clock = SimpleNamespace(snapshot=lambda *keys: None)
    with patch("management_common.state.notifications.generations", return_value=clock):
        scheduler.start()
        assert entered.wait(2)
    try:
        assert entered.wait(2), 'users beyond the eighth must not queue behind a long poll'
        release.set()
        assert done.wait(2)
        assert set(flushed) == set(users)
    finally:
        scheduler.close()
        release.set()
        scheduler.manager.join(2)
        for worker in scheduler.workers.values():
            worker.join(2)


def test_watch_backoff_cursor_snapshot_required_and_durable_resume(reminder, monkeypatch):
    r = reminder
    r.box['items'] = [mention('baseline')]
    enable(r, mention=True)
    requests = []
    fail = [True]
    def watch(actor, instruction, arguments):
        requests.append(deepcopy(arguments))
        if fail[0]:
            raise ConnectionError('synthetic disconnect')
        return [dict(cursor='reconnected', keys=[], snapshot_required=True)]
    monkeypatch.setattr(r.portal, 'first_batch', watch)
    assert r.notices.scan(ACTOR) == 2
    assert r.notices.scan(ACTOR) == 2 and len(requests) == 1
    r.now[0] += 2
    fail[0] = False
    r.box['items'].append(mention('offline-new'))
    scan_or_retry(r)
    assert [row['source_message_id'] for row in r.notices.pending(ACTOR)] == ['offline-new']
    def quiet(actor, instruction, arguments):
        requests.append(deepcopy(arguments))
        r.now[0] += arguments['timeout_seconds']
        return [dict(cursor='reconnected', keys=[])]
    monkeypatch.setattr(r.portal, 'first_batch', quiet)
    r.notices.scan(ACTOR)
    assert requests[-1]['after_cursor'] == 'reconnected' and requests[-1]['timeout_seconds'] == 25
    r.box['items'].append(mention('missed-event'))
    r.notices.scan(ACTOR)
    assert requests[-1]['timeout_seconds'] == 25
    assert {row['source_message_id'] for row in r.notices.pending(ACTOR)} == {'offline-new'}


def test_busy_actor_defers_refresh_and_notifications_without_losing_cursor(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('during-send')]
    scheduler = NotificationScheduler(r.adapter)
    from management_common.state import reads
    def boundary():
        with r.notices.router.connect() as c:
            return reads.read_data(c.raw, ACTOR, r.notices.watch_key(ACTOR))
    before = boundary()
    r.adapter.store.update(ACTOR, get_updates_buf="before")
    account = r.adapter.store.account(ACTOR)

    with r.adapter.store.lock(ACTOR):
        r.adapter.refresh(ACTOR)
        scheduler._flush(ACTOR)
        assert r.notices.scan(ACTOR) == 1
        assert boundary() == before
        assert not r.server.sent
        r.adapter.poll_once(ACTOR)
        assert r.adapter.store.account(ACTOR)['get_updates_buf'] == 'cursor'
        r.adapter.store.finish_empty_poll(account, 'stale')
        assert r.adapter.store.account(ACTOR)['get_updates_buf'] == 'cursor'

    r.notices.scan(ACTOR, on_pending=scheduler._flush)
    assert len(r.server.sent) == 1


def test_web_owner_recovers_failed_watch_once(reminder, monkeypatch):
    from management_common.tasks import store as tasks
    from management_portal.features.telepus import notification_retry, portal_client, router_store
    from tests.support.telepus_bridge_support import claim_and_run

    r = reminder
    enable(r, mention=True)
    watch = r.portal.first_batch
    def unavailable(*args):
        raise ConnectionError("test")
    monkeypatch.setattr(r.portal, "first_batch", unavailable)
    assert r.notices.scan(ACTOR) == 2
    with r.notices.router.transaction() as c:
        job = notification_retry.active(c.raw, ACTOR)
        assert job["owner_service"] == "Web" and job["progress"]["failures"] == 1
        tasks.record(c.raw, notification_retry.KIND, job["task_id"], values={"next_attempt_at": tasks.NOW})

    monkeypatch.setattr(r.portal, "first_batch", watch)
    monkeypatch.setattr(portal_client, "PortalClient", lambda **_: r.portal)
    monkeypatch.setattr(router_store, "RouterStore", lambda: r.notices.router)
    r.box["items"] = [mention("resumed")]
    for _ in range(2):
        claim_and_run(notification_retry.KIND, job["task_id"],
                      lambda attempt: notification_retry.run(attempt["task_id"], attempt["payload"]))
    assert [row["source_message_id"] for row in r.notices.pending(ACTOR)] == ["resumed"]
    with r.notices.router.connect() as c:
        assert tasks.read_task(c.raw, notification_retry.KIND, job["task_id"])["state"] == "succeeded"
