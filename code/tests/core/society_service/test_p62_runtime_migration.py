from collections import Counter

from management_portal.society_service import background_handlers, background_tasks as tasks
from management_portal.society_service.resident import recovery_tasks
from management_portal.society_service.state_store import get_lineage_data_store
from scripts import migrate_p62_runtime as migration
from tests.support.conversation_account_resolution_batch_test_support import catalog, populate


def test_recovery_migration_preserves_entire_entry_and_replays(catalog):
    from psycopg.types.json import Jsonb

    rid, = populate(1)
    db = get_lineage_data_store().database
    entry = {"attempts": 2, "checked_at": 100, "tried_accounts": ["a"],
             "pending_restart": {"idempotency_key": "first"}, "provider_update": {"revision": 5}}
    with db.transaction() as c:
        c.execute("ALTER TABLE resident_sessions ADD COLUMN work_recovery_json jsonb")
        c.execute("""INSERT INTO resident_sessions(resident_id,work_recovery_json) VALUES(%s,%s)
                     ON CONFLICT(resident_id) DO UPDATE SET work_recovery_json=EXCLUDED.work_recovery_json""",
                  (rid, Jsonb({"original": entry})))
        before = Counter()
        migration.schema(c, False, before)
        assert before["recovery_entries"] == 1
        migration.schema(c, True, Counter())
        assert recovery_tasks.entries({"resident_id": rid}) == {"original": entry}
        original_task = tasks.current(c, tasks.RECOVERY, [rid, "original"])["task_id"]
        again = Counter()
        migration.schema(c, True, again)
        assert again["recovery_entries"] == 0
        assert tasks.current(c, tasks.RECOVERY, [rid, "original"])["task_id"] == original_task
        for phase in (migration.preparations, migration.recover, migration.legacy_quota, migration.pending_work):
            phase(c, True, Counter())
        migration.originals(c, True, Counter(), [rid])


def test_original_repair_preserves_envelope_and_replays(team, monkeypatch):
    from management_portal.society_service.resident import execution_work, record_domain
    from tests.support.resident_mailbox_test_support import _queue

    rid, (head, tail) = _queue(team, 2)
    db = get_lineage_data_store().database
    record = record_domain.find_resident(rid)
    expected = execution_work.read(record)["queue"]
    with db.transaction() as c:
        c.execute("UPDATE resident_mailbox SET place='pending' WHERE resident_id=%s AND message_id=%s", (rid, tail))
        c.execute("UPDATE conversation_input_states SET updated_at='2026-12-01' WHERE resident_id=%s AND message_id=%s", (rid, tail))
        for apply, count in ((False, 1), (True, 1), (True, 0)):
            report = Counter()
            migration.originals(c, apply, report, [rid])
            assert report["orphan_inputs"] == count
        work = execution_work.read(record)
        assert work["user_message_id"] == head and work["queue"] == expected


from tests.support.team_workflow_test_support import team
from tests.support.cross_owner_storage_test_support import owners


def test_duty_callback_releases_only_matching_notice(catalog):
    db = get_lineage_data_store().database
    key = ["family", "member", "original", "recovery"]
    with db.transaction() as c:
        duty = tasks.admit(c, tasks.DUTY, key, {})
        notice = tasks.admit(c, tasks.NOTICE, key[:1], {"resident_id": key[1], "message_id": key[2]})
        background_handlers.release_duty_slot("superseded", {"key": key})
        assert tasks.current(c, tasks.NOTICE, key[:1])["task_id"] == notice
        background_handlers.release_duty_slot(duty, {"key": key})
        assert tasks.current(c, tasks.NOTICE, key[:1]) is None
        background_handlers.release_duty_slot(duty, {"key": key}, "expired")
        assert tasks.store.read_task(c, tasks.NOTICE, notice)["state"] == "succeeded"


def test_preparation_cutover_releases_reservation_without_ending_input(team):
    from management_portal.society_service.resident import execution_work, record_domain
    from tests.support.resident_mailbox_test_support import _queue

    rid, (mid, tail) = _queue(team, 2)
    record = record_domain.find_resident(rid)
    db = get_lineage_data_store().database
    before = execution_work.read(record)
    with db.transaction() as c:
        c.execute("UPDATE resident_execution_work SET progress_json=progress_json-'intake_admitted_at' WHERE resident_id=%s", (rid,))
        c.execute("UPDATE conversation_input_states SET state='queued' WHERE resident_id=%s AND message_id=%s", (rid, mid))
        c.execute("UPDATE residents SET intake_open=true WHERE resident_id=%s", (rid,))
        c.execute("""UPDATE resident_execution_work SET progress_json=progress_json || '{"mailbox_held":true}'::jsonb
                     WHERE resident_id=%s""", (rid,))
        report = Counter()
        migration.preparations(c, True, report)
        assert report["held_preparations"] == 0
        c.execute("UPDATE residents SET intake_open=false WHERE resident_id=%s", (rid,))
        for apply, expected in ((False, 1), (True, 1), (True, 0)):
            report = Counter()
            migration.preparations(c, apply, report)
            assert report["held_preparations"] == expected
        current = execution_work.read(record)
        assert not current.get("execution_id")
        assert [i["user_message_id"] for i in current["queue"]] == [mid, tail]
        assert current["queue"][0]["retry_of_execution_id"] == before["execution_id"]
        assert current["queue"][0]["input_message"] == before["input_message"]


def test_old_notice_requires_observed_outcome(catalog):
    with get_lineage_data_store().database.transaction() as c:
        c.execute("CREATE TEMP TABLE instruction_executions(instruction text,request_key text,status text,error_json jsonb)")
        assert migration.prior_delivery(c, "notice") == "unattempted"
        c.execute("""INSERT INTO instruction_executions VALUES('DeliverMessage','notice','failed',
            '{"commit_state":"unknown"}')""")
        assert migration.prior_delivery(c, "notice") == "unknown"
        c.execute("""UPDATE instruction_executions SET error_json='{"commit_state":"not_committed"}'""")
        assert migration.prior_delivery(c, "notice") == "not_committed"
        c.execute("UPDATE instruction_executions SET status='committed'")
        assert migration.prior_delivery(c, "notice") == "committed"
