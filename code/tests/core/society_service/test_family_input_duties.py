"""Isolated PostgreSQL evidence for Family event registration, migration and deadlines."""

import os

import psycopg
import pytest
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_portal.society_service.family import maintenance_store as store
from management_portal.society_service.templates.family_duty_sources import emit
from management_portal.society_service import background_tasks as jobs
from management_portal.society_service.lineage import human_notifications
from management_portal.society_service.publication_tasks import run_inline


@pytest.fixture
def db():
    jobs.store.install()
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as c:
        c.execute("CREATE SCHEMA duty_test")
        c.execute("SET LOCAL search_path=duty_test")
        c.execute(
            "CREATE TABLE families(family_id text PRIMARY KEY,lineage_id text,deleted_at timestamptz,personal_ama_id text,review_interval_seconds int,policy_review_seconds int,policy_enabled text[])"
        )
        c.execute(
            "CREATE TABLE family_residents(family_id text,resident_id text,role text,PRIMARY KEY(family_id,resident_id))"
        )
        c.execute("CREATE TABLE resident_mailbox(resident_id text,message_id text,place text)")
        c.execute("CREATE TABLE conversation_states(resident_id text PRIMARY KEY,state_json jsonb)")
        c.execute("CREATE TABLE lineage_shared_state(lineage_id text PRIMARY KEY,cells_json jsonb)")
        c.execute(
            "CREATE TABLE conversation_input_states(resident_id text,message_id text,state text, PRIMARY KEY(resident_id,message_id))"
        )
        for n in range(3):
            c.execute("INSERT INTO families VALUES (%s,'lineage',NULL,'',600)", (f"fbi_{n}",))
            c.execute("INSERT INTO family_residents VALUES (%s,%s,'member')", (f"fbi_{n}", f"resident_{n}"))
        store.install(c)
        yield c
        c.rollback()


def count(c, kind):
    return c.execute(
        f"SELECT count(*) AS n FROM {jobs.table()} WHERE kind=%s AND subject=%s "
        f"AND payload->'key'->>3=%s AND state IN {jobs.ACTIVE}",
        (jobs.DUTY, "fbi_0", kind),
    ).fetchone()["n"]


def test_indexed_point_check_and_terminal_removal(db):
    db.execute("INSERT INTO resident_mailbox VALUES ('resident_0','context','info')")
    store.observe(db, "resident_0", "context", "queued")
    for n in range(1000):
        store.observe(db, "resident_0", str(n), "queued")
    store.observe(db, "resident_0", "507", "queued")
    assert count(db, "recovery") == 1000
    key = ("fbi_0", "resident_0", "507", "recovery")
    task_id = jobs.current(db, jobs.DUTY, key)["task_id"]
    db.execute(f"ANALYZE {jobs.table()}")
    for statement in ("SELECT attempts FROM", "UPDATE"):
        operation = (f"SELECT attempts FROM {jobs.table()}" if statement.startswith("SELECT")
                     else f"UPDATE {jobs.table()} SET next_attempt_at=now()")
        plan = db.execute("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + operation +
                          " WHERE kind=%s AND task_id=%s", (jobs.DUTY, task_id)).fetchone()["QUERY PLAN"][0]["Plan"]
        scan = plan["Plans"][0] if "Plans" in plan else plan
        assert scan["Actual Rows"] == 1 and "Index" in scan["Node Type"]
        assert "task_id" in scan["Index Cond"]

    def claim(identifier, *, expired=False):
        return jobs.store.claim_one(db, "duty-test", jobs.DUTY, identifier,
                                    owner_service="SocietyService", lease_seconds=90, expired=expired)

    store.observe(db, "resident_0", "507", "failed")
    attempt = claim(task_id)
    assert attempt["payload"]["key"] == list(key)
    assert jobs.store.finish(db, attempt, delay=300)
    assert claim(task_id) is None
    store.observe(db, "resident_0", "507", "completed")
    assert count(db, "recovery") == 999 and count(db, "review") == 1
    store.observe(db, "resident_0", "508", "cancelled")
    assert count(db, "recovery") == 998
    review = jobs.current(db, jobs.DUTY, (*key[:3], "review"))
    db.execute(f"UPDATE {jobs.table()} SET deadline_at=now(), next_attempt_at=now() "
               "WHERE kind=%s AND task_id=%s", (jobs.DUTY, review["task_id"]))
    assert jobs.store.finish(db, claim(review["task_id"], expired=True))
    assert claim(review["task_id"]) is None and count(db, "review") == 0


def test_template_size_is_constant():
    def keys(count):
        result = []

        def put(key, kind, **fields):
            result.append((key, fields))
            return key

        family = dict(
            title="Team",
            facade="facade",
            router="router",
            steward="steward",
            goal="goal",
            members=list(map(str, range(count))),
            route_threshold=60,
        )
        emit({"id": "lineage", "function_blocks": []}, {"id": "family", "family": family, "elements": []}, put)
        return result

    small = keys(1)
    assert small == keys(1000)
    assert [key for key, _ in small] == ["facade_inbox", "watch_facade", "router", "route_relay", "route", "relay"]


from tests.support.family_tasks_test_support import (
    configured_family,
    lineage,
    charters,
    future_creation_store,
)


def advance_duty(database, fid, rid, mid, kind="recovery"):
    from management_portal.society_service.family.maintenance import run

    with database.read() as c:
        row = jobs.current(c, jobs.DUTY, (fid, rid, mid, kind))
    assert row is not None
    assert run_inline(jobs.DUTY, row["task_id"], run)


def test_receipt_events_stop_without_human_alert(configured_family, monkeypatch, caplog):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    body, block = configured_family
    family = block["family"]
    rid = family["members"][0]
    mid = "msg_" + "1" * 32
    database = get_lineage_data_store().database
    repo = get_repository()
    repo.set_input_state(rid, mid, "queued")
    repo.set_input_state(rid, mid, "failed")
    states = {
        member: {"state": {"intake_state": "open", "work_state": "idle"}}
        for member in [rid, family["steward"], family["facade"]]
    }
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {k: states[k] for k in ids})
    sent = []

    def deliver(family, target, ref, envelope, policy="enqueue_and_trigger"):
        sent.append(envelope)
        repo.set_input_state(target, envelope["message_id"], "queued")

    alerts = []
    monkeypatch.setattr(maintenance, "send", deliver)
    monkeypatch.setattr(human_notifications, "_notification_transaction", lambda lid: alerts.append(lid))
    for attempt in range(1, 4):
        advance_duty(database, block["id"], rid, mid)
        assert len(sent) == attempt and not alerts
        assert "${" not in sent[-1]["content_parts"][0]["text"]
        repo.set_input_state(family["steward"], sent[-1]["message_id"], "completed")
    advance_duty(database, block["id"], rid, mid)
    assert not alerts
    assert mid in caplog.text
    assert repo.input_state(rid, mid)["state"] == "failed"
    with database.read() as c:
        assert not jobs.current(c, jobs.DUTY, (block["id"], rid, mid, "recovery"))
        assert not jobs.current(c, jobs.NOTICE, (block["id"],))


def test_terminal_recovery_failure_is_logged_without_human_alert(configured_family, monkeypatch, caplog):
    from management_common.operation.errors import OperationError
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.state_store import get_lineage_data_store

    lineage_body, block = configured_family
    fid, family = block["id"], block["family"]
    rid, mid = family["members"][0], "msg_" + "2" * 32
    key = (fid, rid, mid, "recovery")
    database = get_lineage_data_store().database

    def prepare(c):
        store.enqueue(c, *key)
        store.reserve(c, fid, rid, mid, "review", family["steward"], 1, "")
        return jobs.current(c, jobs.DUTY, key)["task_id"]

    def fail_recovery(*args):
        raise OperationError("Conflicting delivery", code="instruction.idempotency_conflict")

    task_id = database.write(prepare)
    monkeypatch.setattr(maintenance, "process", fail_recovery)
    assert run_inline(jobs.DUTY, task_id, maintenance.run)
    with database.read() as c:
        row = c.execute(
            f"SELECT state FROM {jobs.table()} WHERE kind=%s AND task_id=%s",
            (jobs.DUTY, task_id),
        ).fetchone()
        assert row["state"] == "failed"
        assert not jobs.current(c, jobs.NOTICE, (fid,))
    assert "instruction.idempotency_conflict" in caplog.text
    notices = get_lineage_data_store().human_notification_records([lineage_body["lineage_id"]])
    assert not notices


def test_queued_steward_input_waits_without_recovery_alert(monkeypatch):
    from types import SimpleNamespace

    from management_portal.society_service.family import maintenance

    def unexpected_alert(*args, **kwargs):
        pytest.fail("A waiting input must not notify the user")

    monkeypatch.setattr(human_notifications, "_notification_transaction", unexpected_alert)
    repo = SimpleNamespace(input_statuses_by_id=lambda keys: {keys[0]: {"state": "queued"}})
    item = {"resident_id": "steward", "message_id": "input"}
    family = {"steward": "steward", "facade": "facade"}
    states = {"steward": {"intake_state": "closed"}, "facade": {"intake_state": "open"}}
    assert maintenance.recover(None, repo, item, family, states) == "waiting"


def test_reviewed_failure_requires_reply_after_original_failure():
    from types import SimpleNamespace
    from management_portal.society_service.family.maintenance import reviewed_failure

    notice = {"steward": "steward", "notice_id": "review"}
    review = {"state": "completed", "reply_message_ids": ["reply"]}
    def read_review(resident, message):
        assert (resident, message) == ("steward", "review")
        return review
    repo = SimpleNamespace(message=lambda *_: {"created_at": "2026-12-01T10:00:00Z"}, input_state=read_review)
    old = {"updated_at": "2026-11-28T03:03:35Z"}
    assert reviewed_failure(repo, notice, old)
    assert not reviewed_failure(repo, notice, {"updated_at": "2026-12-01T10:01:00Z"})
    review["reply_message_ids"] = []
    assert not reviewed_failure(repo, notice, old)


def test_review_coalesces_completed_work_and_keeps_other_intervals(configured_family, monkeypatch):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    _, block = configured_family
    family = block["family"]
    repo = get_repository()
    database = get_lineage_data_store().database
    for n, rid in enumerate(family["members"]):
        mid = f"msg_{n + 801:032x}"
        repo.set_input_state(rid, mid, "queued")
        repo.set_input_state(rid, mid, "completed")

    def current_states(ids):
        return {rid: {"state": {"work_state": "idle", "intake_state": "open"}} for rid in ids}

    monkeypatch.setattr(repo, "state_snapshots", current_states)
    monkeypatch.setattr(repo, "message", lambda *args: {"role": "user"})
    monkeypatch.setattr(repo, "message_business_ref", lambda *args: "")
    monkeypatch.setattr(maintenance.held_infos, "is_info", lambda *args: False)

    reviews = [(block["id"], rid, f"msg_{n + 801:032x}", "review")
               for n, rid in enumerate(family["members"])]
    with database.transaction() as c:
        ids = [jobs.current(c, jobs.DUTY, key)["task_id"] for key in reviews]
        for key in reviews:
            store.wake(c, key)
    accepted = []

    def receive(family, target, ref, message, policy="enqueue_and_trigger"):
        assert ref == "family-review"
        accepted.append(message)
        repo.set_input_state(target, message["message_id"], "queued")

    monkeypatch.setattr(maintenance, "send", receive)
    for task_id in ids:
        run_inline(jobs.DUTY, task_id, maintenance.run)
    with database.read() as c:
        notice, = c.execute(
            f"SELECT task_id FROM {jobs.table()} WHERE kind=%s AND subject=%s "
            "AND payload->'key'->>3='review_notice' AND state='queued'",
            (jobs.DUTY, block["id"]),
        ).fetchall()
    assert run_inline(jobs.DUTY, notice["task_id"], maintenance.run)
    assert len(accepted) == 1
    with database.read() as c:
        rows = [jobs.store.read_task(c, jobs.DUTY, task_id) for task_id in ids]
    assert len(rows) == 2
    assert all(row["state"] == "succeeded" and row["result_ref"]["status"] == "reviewed"
               and row["deadline_at"] for row in rows)


def test_missing_receipt_and_intake_closes_after_admission(configured_family, monkeypatch):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    _, block = configured_family
    family = block["family"]
    rid = family["members"][0]
    mid = "msg_" + "b" * 32
    repo = get_repository()
    database = get_lineage_data_store().database
    repo.set_input_state(rid, mid, "queued")
    database.write(lambda c: store.enqueue(c, block["id"], rid, "missing", "recovery"))
    intake = {rid: "open"}
    monkeypatch.setattr(
        repo,
        "state_snapshots",
        lambda ids: {k: {"state": {"intake_state": intake.get(k, "open")}} for k in ids},
    )
    sent = []
    monkeypatch.setattr(maintenance, "send", lambda *args: sent.append(args))

    def expedite():
        database.write(
            lambda c: store.wake(c, (block["id"], rid, mid, "recovery"))
        )
        advance_duty(database, block["id"], rid, mid)

    advance_duty(database, block["id"], rid, "missing")
    expedite()
    assert not sent
    with database.read() as c:
        assert not jobs.current(c, jobs.DUTY, (block["id"], rid, "missing", "recovery"))
    intake[rid] = "closed"
    expedite()
    assert not sent  # The persisted gate has already opened.
    from management_portal.society_service.resident import catalog, management_domain
    management_domain._commit_manual_resident_intake_state(
        catalog.get_catalog().get(rid), "closed", allow_quota_override=True)
    expedite()
    assert len(sent) == 1
    repo.set_input_state(rid, mid, "cancelled")
    with database.read() as c:
        assert not jobs.current(c, jobs.DUTY, (block["id"], rid, mid, "recovery"))


def test_recovery_uses_family_delivery_and_survives_lost_ack(configured_family, monkeypatch):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident import intake_domain, protocol
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store
    from tests.support.family_tasks_test_support import deliver_resident_message_content

    _, block = configured_family
    family = block["family"]
    rid, mid = family["members"][0], "msg_" + "d" * 32
    repo = get_repository()
    database = get_lineage_data_store().database
    monkeypatch.setattr(intake_domain, "deliver_resident_message_content", deliver_resident_message_content)
    monkeypatch.setattr(protocol, "deliver_resident_input", REAL_DELIVER_RESIDENT_INPUT)
    monkeypatch.setattr(
        repo, "state_snapshots", lambda ids: {k: {"state": {"intake_state": "open"}} for k in ids}
    )
    repo.set_input_state(rid, mid, "failed")
    key = (block["id"], rid, mid, "recovery")
    with database.read() as c:
        task = jobs.current(c, jobs.DUTY, key)
    from management_common.tasks.attempts import attempt_scope
    def claim(c, owner):
        return jobs.store.claim_one(c, owner, jobs.DUTY, task["task_id"],
                                    owner_service="SocietyService", lease_seconds=90)

    first = database.write(lambda c: claim(c, "lost-worker"))
    # Lose the worker after delivery, before the fenced settlement runs.
    with monkeypatch.context() as m, attempt_scope(first):
        real_send = maintenance.send
        def send_then_crash(*args):
            real_send(*args)
            raise ConnectionError("worker lost after admission")
        m.setattr(maintenance, "send", send_then_crash)
        with pytest.raises(ConnectionError, match="lost after admission"):
            maintenance.run(first["task_id"], first["payload"])
    with database.read() as c:
        notice = jobs.current(c, jobs.NOTICE, (block["id"],))["payload"]
    target = family["steward"]
    assert repo.message(target, notice["notice_id"])["author_id"] == family["facade"]
    assert repo.message_business_ref(target, notice["notice_id"]) == "duty/family-recovery"
    assert repo.input_state(target, notice["notice_id"])["state"] == "queued"
    with database.transaction() as c:
        c.execute(f"UPDATE {jobs.table()} SET lease_until=now() WHERE kind=%s AND task_id=%s",
                  (jobs.DUTY, task["task_id"]))
        retry = claim(c, "next-worker")
        assert retry["attempts"] > first["attempts"]
        assert not jobs.store.finish(c, first)
    with attempt_scope(retry):
        monkeypatch.setattr(maintenance, "send", lambda *_: pytest.fail("duplicate recovery notice"))
        assert maintenance.run(retry["task_id"], retry["payload"]) > 0
    with database.read() as c:
        assert jobs.current(c, jobs.DUTY, key)["state"] == "queued"



@pytest.mark.parametrize("disposition", ["verified", "legacy", "blocked", "other-request", "other-author"])
def test_completed_recovery_disposition(configured_family, monkeypatch, disposition):
    from management_portal.society_service.family import maintenance, tasks
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    from management_portal.society_service.resident.input_queue_domain import build_message

    _, block = configured_family
    family = block["family"]
    rid, mid = family["members"][0], "msg_" + "7" * 32
    db = get_lineage_data_store().database
    repo = get_repository()
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {k: {"state": {"intake_state": "open"}} for k in ids})
    repo.set_input_state(rid, mid, "failed", updated_at="2026-11-28T10:17:36.931000Z")
    notice_ids = []
    def send(family, target, ref, envelope, policy="enqueue_and_trigger"):
        assert tasks.delivery_confirmation_line(mid) in envelope["content_parts"][0]["text"]
        source = build_message("user", envelope["content_parts"][0]["text"], family["facade"])
        source["message_id"] = envelope["message_id"]
        repo.append_message(target, source)
        notice_ids.append(envelope["message_id"])
        repo.set_input_state(target, notice_ids[-1], "queued")
    alerts = []
    monkeypatch.setattr(maintenance, "send", send)
    monkeypatch.setattr(human_notifications, "_notification_transaction", lambda lid: alerts.append(lid))
    advance_duty(db, block["id"], rid, mid)
    notice_id, = notice_ids
    steward = family["steward"]
    text = "需要人工处理"
    if disposition != "blocked":
        marker = tasks.recovery_closure_line if disposition == "legacy" else tasks.delivery_confirmation_line
        text = "已核对发布回执。\n" + marker("other" if disposition == "other-request" else mid)
    reply = build_message("agent", text, rid if disposition == "other-author" else steward,
                          reply_to_message_id=notice_id)
    repo.append_message(steward, reply)
    repo.set_input_state(steward, notice_id, "completed")
    advance_duty(db, block["id"], rid, mid)
    assert not alerts
    assert repo.input_state(rid, mid)["state"] == ("completed" if disposition == "verified" else "failed")
    with db.read() as c:
        assert not jobs.current(c, jobs.DUTY, (block["id"], rid, mid, "recovery"))


def test_resumed_source_releases_finished_review_slot_only(db):
    key = ("fbi_0", "resident_0", "source", "recovery")
    store.enqueue(db, *key)
    store.reserve(db, *key[:3], "review", "steward", 2, "")
    db.execute("""INSERT INTO conversation_input_states VALUES
        ('resident_0','source','queued'),('steward','review','running')""")

    def reserved():
        return jobs.current(db, jobs.NOTICE, key[:1])

    store.release_slot(db, key, progressing=True)
    assert reserved()
    task = jobs.current(db, jobs.DUTY, key)
    def claim(owner):
        return jobs.store.claim_one(db, owner, jobs.DUTY, task["task_id"],
                                    owner_service="SocietyService", lease_seconds=90)
    previous = claim("previous")
    db.execute(f"UPDATE {jobs.table()} SET lease_until=now() WHERE kind=%s AND task_id=%s",
               (jobs.DUTY, task["task_id"]))
    current = claim("current")
    db.execute("UPDATE conversation_input_states SET state='completed' WHERE message_id='review'")
    assert not jobs.store.finish(db, previous)
    assert reserved()
    db.execute("UPDATE conversation_input_states SET state='failed' WHERE message_id='source'")
    store.release_slot(db, key, progressing=True)
    assert reserved()
    db.execute("UPDATE conversation_input_states SET state='queued' WHERE message_id='source'")
    store.release_slot(db, key, progressing=True)
    assert not reserved()
    assert current["attempts"] == 2


@pytest.mark.parametrize(("author", "ref", "needs_update", "current_id", "delivery", "retired", "sent"), [
    ("front", "duty/family-work-summary", False, "old", None, True, []),
    ("front", "duty/family-summary", True, "new", "accepted", True, []),
    ("front", "duty/family-work-summary", True, "new", "unsubmitted", True, ["new"]),
    ("front", "duty/family-work-summary", True, "old", "accepted", False, []),
    ("front", "duty/family-work-summary", True, "new", "conflict", False, []),
    ("front", "", False, "old", None, False, []),
    ("user", "duty/family-work-summary", False, "old", None, False, []),
])
def test_only_superseded_steward_rollups_retire(monkeypatch, author, ref, needs_update, current_id,
                                                 delivery, retired, sent):
    from types import SimpleNamespace
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident_context import work_summary

    original = {"role": "user", "author_id": author, "business_ref": ref}
    records = {("steward", "old"): original}
    repo = SimpleNamespace(messages=SimpleNamespace(stored_messages_many=lambda keys: {k: records[k] for k in keys}))
    rollup = {"needs_update": needs_update, "notification": {"message_id": current_id},
              "notification_delivery": {"status": delivery}}
    monkeypatch.setattr(work_summary, "get_facade_summary_inputs", lambda *args, **kwargs: rollup)
    submissions = []
    monkeypatch.setattr(maintenance, "send", lambda family, target, ref, notice: submissions.append(notice["message_id"]))
    family = {"steward": "steward", "facade": "front"}
    decision = maintenance.steward_duty_disposition(None, repo, family, "family", "old", {})
    assert decision == ("closed" if retired else None)
    if delivery == "unsubmitted":
        assert maintenance.steward_duty_disposition(None, repo, family, "family", "old", {"intake_state": "closed"}) == "waiting"
    assert submissions == sent


def test_steward_inputs_do_not_wait_behind_unrelated_recovery(configured_family, monkeypatch):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    _, block = configured_family
    family = block["family"]
    steward = family["steward"]
    rid = family["members"][0]
    db = get_lineage_data_store().database
    db.write(lambda c: store.reserve(c, block["id"], rid, "source", "review", steward, 2, ""))
    repo = get_repository()
    mid = "msg_" + "a" * 32
    repo.set_input_state(steward, mid, "failed")
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {k: {"state": {"intake_state": "open"}} for k in ids})
    alerts = []
    monkeypatch.setattr(human_notifications, "_notification_transaction", lambda lid: alerts.append(lid))
    advance_duty(db, block["id"], steward, mid)
    assert not alerts
    assert repo.input_state(steward, mid)["state"] == "failed"
    with db.read() as c:
        assert jobs.current(c, jobs.NOTICE, (block["id"],))["payload"]["notice_id"] == "review"


def test_late_delivery_confirmation_cannot_close_reopened_input(configured_family):
    from management_portal.society_service.resident.conversation_stream import get_repository

    _, block = configured_family
    repo = get_repository()
    rid, steward = block["family"]["members"][0], block["family"]["steward"]
    mid = "msg_" + "b" * 32
    failed = repo.set_input_state(rid, mid, "failed")
    repo.reopen_input(rid, mid)
    assert not repo.inputs.resolve_verified_delivery(rid, mid, failed["updated_at"], steward, "review")
    assert repo.input_state(rid, mid)["state"] == "queued"


@pytest.mark.parametrize(("queued_count", "obsolete"), [(0, True), (2, False), (None, False)])
def test_queue_notice_needs_a_current_backlog(configured_family, monkeypatch, queued_count, obsolete):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    _, block = configured_family
    family = {**block["family"], "queue_threshold": 1}
    repo = get_repository()
    mid = "queue-notice"
    monkeypatch.setattr(repo.messages, "stored_messages_many", lambda keys: {keys[0]: {
        "role": "user", "author_id": family["facade"], "business_ref": "duty/family-queue",
    }})
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {
        rid: {"state": {"queued_count": queued_count}} for rid in ids
    })
    decision = maintenance.steward_duty_disposition(get_lineage_data_store().database, repo, family, block["id"], mid, {})
    assert decision == ("closed" if obsolete else None)


def test_queue_notice_content_survives_retry_and_recreated_duty(configured_family, monkeypatch):
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident.conversation_stream import get_repository
    from management_portal.society_service.state_store import get_lineage_data_store

    _, block = configured_family
    rid = block["family"]["members"][0]
    db = get_lineage_data_store().database
    repo = get_repository()
    count = 5
    admitted = False
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {
        member: {"state": {"queued_count": count if member == rid else 0}} for member in ids
    })
    monkeypatch.setattr(repo, "message_business_ref", lambda *_: "duty/family-queue" if admitted else "")
    monkeypatch.setattr(maintenance, "task_text", lambda family, trigger, facts: str(facts["queue_length"]))
    seen = []
    from management_portal.hatg.contracts import InstructionError
    def send(family, target, ref, notice):
        seen.append(notice)
        if len(seen) == 1:
            raise InstructionError("instruction.unknown", "ack lost", retryable=True)
    monkeypatch.setattr(maintenance, "send", send)
    key = (block["id"], rid, "stable-queue-head", "queue")
    db.write(lambda c: store.enqueue(c, *key))
    advance_duty(db, *key)
    count = 6
    db.write(lambda c: store.wake(c, key))
    advance_duty(db, *key)
    assert seen[0] == seen[1]
    assert seen[0]["content_parts"][0]["text"] == "5"
    admitted = True
    assert db.write(lambda c: store.enqueue(c, *key))
    advance_duty(db, *key)
    assert len(seen) == 2
