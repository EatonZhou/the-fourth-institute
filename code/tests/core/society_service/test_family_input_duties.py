"""Isolated PostgreSQL evidence for Family event registration, migration and deadlines."""

import json
import os

import psycopg
import pytest
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_portal.society_service.family import maintenance_store as store
from management_portal.society_service.templates.family_duty_sources import emit


@pytest.fixture
def db():
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as c:
        c.execute("CREATE SCHEMA duty_test")
        c.execute("SET LOCAL search_path=duty_test")
        c.execute(
            "CREATE TABLE families(family_id text PRIMARY KEY,lineage_id text,deleted_at timestamptz,personal_ama_id text,review_interval_seconds int)"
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
    return c.execute("SELECT count(*) AS n FROM family_input_duties WHERE kind=%s", (kind,)).fetchone()["n"]


def test_indexed_point_check_and_terminal_removal(db):
    db.execute("INSERT INTO resident_mailbox VALUES ('resident_0','context','info')")
    store.observe(db, "resident_0", "context", "queued")
    for n in range(1000):
        store.observe(db, "resident_0", str(n), "queued")
    store.observe(db, "resident_0", "507", "queued")
    assert count(db, "recovery") == 1000
    db.execute("ANALYZE family_input_duties")
    explain = db.execute(
        "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) SELECT attempts FROM family_input_duties WHERE " + store.KEY,
        ("fbi_0", "resident_0", "507", "recovery"),
    ).fetchone()["QUERY PLAN"][0]["Plan"]
    assert explain["Actual Rows"] == 1 and "Index" in explain["Node Type"]
    print(
        json.dumps(
            {
                k: v
                for k, v in explain.items()
                if k
                in {
                    "Actual Rows",
                    "Index Name",
                    "Node Type",
                    "Shared Hit Blocks",
                    "Shared Read Blocks",
                    "Index Cond",
                }
            }
        )
    )
    update = db.execute(
        "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) UPDATE family_input_duties "
        "SET due_at=now() WHERE " + store.KEY,
        ("fbi_0", "resident_0", "507", "recovery"),
    ).fetchone()["QUERY PLAN"][0]["Plan"]
    child = update["Plans"][0]
    assert child["Actual Rows"] == 1 and child["Index Name"] == "family_input_duties_pkey"
    print(
        json.dumps(
            {
                "operation": "point_update",
                "rows": child["Actual Rows"],
                "index": child["Index Name"],
                "shared_hits": update["Shared Hit Blocks"],
            }
        )
    )
    store.observe(db, "resident_0", "507", "failed")
    item = store.claim(db)
    assert item["message_id"] == "507"
    store.finish(db, item, "requested")
    assert store.claim(db) is None
    store.observe(db, "resident_0", "507", "completed")
    assert count(db, "recovery") == 999 and count(db, "review") == 1
    store.observe(db, "resident_0", "508", "cancelled")
    assert count(db, "recovery") == 998
    db.execute("UPDATE family_input_duties SET expires_at=now()")
    store.expire(db)
    assert store.claim(db) is None and count(db, "review") == 0


@pytest.mark.parametrize("column_type", ["text", "jsonb"])
def test_three_legacy_ledgers_replay(db, column_type):
    cells = {"unrelated": 7}
    for n in range(3):
        rid = f"resident_{n}"
        incidents = {}
        for state in ["completed", "missing", "failed", "queued", "cancelled"]:
            if state != "missing":
                db.execute("INSERT INTO conversation_input_states VALUES (%s,%s,%s)", (rid, state, state))
            incidents[state] = {"resident_id": rid, "message_id": state, "attempts": "2"}
        cells[f"family.fbi_{n}.recovery"] = {"incidents": incidents}
        cells[f"family.fbi_{n}.dispatch_receipts"] = {}
        cells[f"family.fbi_{n}.routing"] = {}
    db.execute("INSERT INTO lineage_shared_state VALUES ('lineage',%s)", (Jsonb({"cells": cells}),))
    db.execute(
        f"ALTER TABLE lineage_shared_state ALTER COLUMN cells_json TYPE {column_type} USING cells_json::{column_type}"
    )
    store.migrate(db)
    store.migrate(db)
    assert count(db, "recovery") == 6
    assert db.execute("SELECT DISTINCT attempts FROM family_input_duties").fetchall() == [{"attempts": 2}]
    assert db.execute("SELECT cells_json::jsonb AS cells_json FROM lineage_shared_state").fetchone()[
        "cells_json"
    ]["cells"] == {"unrelated": 7}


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


def test_receipt_events_escalate_and_stop(configured_family, monkeypatch):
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
    monkeypatch.setattr(maintenance, "create_notification", lambda lid, **kw: alerts.append(kw))
    for attempt in range(1, 4):
        maintenance.drain()
        assert len(sent) == attempt and not alerts
        assert "${" not in sent[-1]["content_parts"][0]["text"]
        repo.set_input_state(family["steward"], sent[-1]["message_id"], "completed")
    maintenance.drain()
    assert len(alerts) == 1 and mid in alerts[0]["message"]
    with database.read() as c:
        assert not c.execute(
            "SELECT 1 FROM family_input_duties WHERE resident_id=%s AND message_id=%s", (rid, mid)
        ).fetchone()
        assert not c.execute(
            "SELECT 1 FROM family_recovery_notices WHERE family_id=%s", (block["id"],)
        ).fetchone()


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

    def expedite(c):
        c.execute("DELETE FROM family_input_duties WHERE kind<>'review'")
        c.execute("UPDATE family_input_duties SET due_at=now()")

    database.write(expedite)
    accepted = []

    def receive(family, target, ref, message, policy="enqueue_and_trigger"):
        assert ref == "family-review"
        accepted.append(message)
        repo.set_input_state(target, message["message_id"], "queued")

    monkeypatch.setattr(maintenance, "send", receive)
    maintenance.drain()
    assert len(accepted) == 1
    with database.read() as c:
        rows = c.execute(
            "SELECT status,due_at,expires_at FROM family_input_duties WHERE kind='review'"
        ).fetchall()
    assert len(rows) == 2
    assert all(row["status"] == "reviewed" and row["due_at"] is None and row["expires_at"] for row in rows)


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
            lambda c: c.execute("UPDATE family_input_duties SET due_at=now() WHERE message_id=%s", (mid,))
        )
        maintenance.drain()

    expedite()
    assert not sent
    with database.read() as c:
        assert not c.execute("SELECT 1 FROM family_input_duties WHERE message_id='missing'").fetchone()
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
        assert not c.execute("SELECT 1 FROM family_input_duties WHERE message_id=%s", (mid,)).fetchone()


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
    item = database.write(store.claim)
    assert maintenance.process(database, item) == "requested"
    with database.read() as c:
        notice = c.execute(
            "SELECT notice_id FROM family_recovery_notices WHERE family_id=%s", (block["id"],)
        ).fetchone()
    target = family["steward"]
    assert repo.message(target, notice["notice_id"])["author_id"] == family["facade"]
    assert repo.message_business_ref(target, notice["notice_id"]) == "duty/family-recovery"
    assert repo.input_state(target, notice["notice_id"])["state"] == "queued"
    # The worker disappeared between durable mailbox admission and acknowledgement.
    database.write(
        lambda c: c.execute("UPDATE family_input_duties SET due_at=now() WHERE message_id=%s", (mid,))
    )
    retry = database.write(store.claim)
    assert retry["lease"] != item["lease"]
    assert maintenance.process(database, retry) == "waiting"
    database.write(lambda c: store.finish(c, item, "closed"))
    with database.read() as c:
        assert (
            c.execute("SELECT lease FROM family_input_duties WHERE message_id=%s", (mid,)).fetchone()[
                "lease"
            ]
            == retry["lease"]
        )


def test_legacy_review_notice_and_unrelated_cells_survive_upgrade(db):
    db.execute("INSERT INTO family_residents VALUES ('fbi_0','steward','steward')")
    newer = [9, "m9"]
    frozen = {"message_id": "notice", "content_parts": [{"type": "text", "text": "旧版冻结的回顾请求"}]}
    ledger = {
        "activity": {"resident_0": newer},
        "reviewed": {},
        "pending": {
            "activity": {"resident_0": [7, "m7"]},
            "message_id": "notice",
            "steward": "steward",
            "envelope": frozen,
        },
    }
    key = "family.fbi_0.review"
    untouched = "family.some-other-owner.review"
    db.execute(
        "INSERT INTO lineage_shared_state VALUES ('lineage',%s)",
        (Jsonb({"cells": {key: ledger, untouched: {"value": 1}}}),),
    )
    store.migrate(db)
    store.migrate(db)
    jobs = db.execute(
        "SELECT message_id,frozen_notice,expires_at FROM family_input_duties ORDER BY message_id"
    ).fetchall()
    assert [r["message_id"] for r in jobs] == ["m9", "notice"]
    assert jobs[1]["frozen_notice"] == frozen and all(r["expires_at"] for r in jobs)
    assert db.execute("SELECT cells_json::jsonb AS cells_json FROM lineage_shared_state").fetchone()[
        "cells_json"
    ]["cells"] == {untouched: {"value": 1}}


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
    monkeypatch.setattr(maintenance, "create_notification", lambda lid, **kw: alerts.append(kw))
    maintenance.drain()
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
    maintenance.drain()
    assert len(alerts) == int(disposition not in {"legacy", "verified"})
    assert repo.input_state(rid, mid)["state"] == ("completed" if disposition == "verified" else "failed")
    with db.read() as c:
        assert not c.execute("SELECT 1 FROM family_input_duties WHERE message_id=%s AND kind='recovery'", (mid,)).fetchone()


def test_resumed_source_releases_finished_review_slot_only(db):
    store.enqueue(db, "fbi_0", "resident_0", "source", "recovery")
    db.execute("""INSERT INTO family_recovery_notices VALUES
        ('fbi_0','resident_0','source','review','steward',2,now()+interval '1 day','')""")
    db.execute("""INSERT INTO conversation_input_states VALUES
        ('resident_0','source','queued'),('steward','review','running')""")

    def claim():
        db.execute("UPDATE family_input_duties SET due_at=now()")
        return store.claim(db)

    def reserved():
        return db.execute("SELECT 1 FROM family_recovery_notices").fetchone()

    store.finish(db, claim(), "progressing")
    assert reserved()
    previous = claim()
    current = claim()
    db.execute("UPDATE conversation_input_states SET state='completed' WHERE message_id='review'")
    store.finish(db, previous, "progressing")
    assert reserved()
    db.execute("UPDATE conversation_input_states SET state='failed' WHERE message_id='source'")
    store.finish(db, current, "progressing")
    assert reserved()
    db.execute("UPDATE conversation_input_states SET state='queued' WHERE message_id='source'")
    store.finish(db, claim(), "progressing")
    assert not reserved()
    assert claim()["attempts"] == 2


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
    db.write(lambda c: c.execute("""INSERT INTO family_recovery_notices
        (family_id,resident_id,message_id,notice_id,steward,attempt,expires_at)
        VALUES (%s,%s,'source','review',%s,2,now()+interval '1 day')""", (block["id"], rid, steward)))
    repo = get_repository()
    mid = "msg_" + "a" * 32
    repo.set_input_state(steward, mid, "failed")
    item = db.write(store.claim)
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {k: {"state": {"intake_state": "open"}} for k in ids})
    alerts = []
    monkeypatch.setattr(maintenance, "create_notification", lambda lid, **kw: alerts.append(kw))
    assert maintenance.process(db, item) == "closed"
    db.write(lambda c: store.finish(c, item, "closed"))
    assert mid in alerts[0]["message"]
    assert repo.input_state(steward, mid)["state"] == "failed"
    with db.read() as c:
        assert c.execute("SELECT notice_id FROM family_recovery_notices WHERE family_id=%s", (block["id"],)).fetchone()["notice_id"] == "review"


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
    monkeypatch.setattr(maintenance, "send", lambda family, target, ref, notice: seen.append(notice))

    def claim():
        store_key = (block["id"], rid, "stable-queue-head", "queue")
        db.write(lambda c: store.enqueue(c, *store_key))
        return db.write(lambda c: c.execute(
            f"UPDATE family_input_duties SET lease='test' WHERE {store.KEY} RETURNING *", store_key
        ).fetchone())

    assert maintenance.process(db, claim()) == "closed"
    count = 6
    assert maintenance.process(db, claim()) == "closed"
    assert seen[0] == seen[1]
    assert seen[0]["content_parts"][0]["text"] == "5"
    admitted = True
    db.write(lambda c: c.execute("DELETE FROM family_input_duties WHERE message_id='stable-queue-head'"))
    assert maintenance.process(db, claim()) == "closed"
    assert len(seen) == 2
