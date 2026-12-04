"""WALL keeps durable submission identity across acceptance and recovery.

:module: workflow.wall
:importance: P1
"""
import pytest

from management_portal.society_service.workflow import lineage_workflows as workflows; from management_portal.society_service.resident import handoff as resident_handoff; from management_portal.features.wall import backend as wall
from management_portal.features.wall import store as wall_store
from tests.support.wall_test_support import wall_project  # noqa: F401

BINDING = {'lineage_id': 'lineage_0123456789ab', 'resident_id': 'resident_0123456789ab',
           'event_source_id': 'event_source_request', 'effect_id': 'effect_request'}


@pytest.fixture
def submission(wall_project, monkeypatch):
    from types import SimpleNamespace

    env = SimpleNamespace(mode='submitted', triggers=[], waits=[])
    monkeypatch.setattr(workflows.WorkflowBindings, 'install', lambda *a, **k: dict(BINDING))
    monkeypatch.setattr(resident_handoff, 'ensure_invocation_resident', lambda **_: dict(BINDING))

    def trigger(self, binding, *, request_id, **kwargs):
        env.triggers.append(request_id)
        saved = wall._read_state()['jobs'][env.job['id']]
        # The real submit_invocation must commit this through WALL's real store
        # before the external workflow could accept any input.
        prepared = workflows.WorkflowBindings.prepare(BINDING, request_id=request_id)
        assert all(saved.get(key) == value for key, value in prepared.items())
        assert saved['status'] == 'preparing' and not saved.get('message_id')
        receipt = {**prepared, 'instruction_id': 'inst_lin_original',
                   'submission_reason': 'original receipt',
                   'submission_error': {'code': 'instruction.interrupted', 'commit_state': 'unknown'}}
        if env.mode == 'pending':
            raise workflows.WorkflowPending(binding, receipt)
        if env.mode == 'not_submitted':
            raise workflows.WorkflowFailed(binding, receipt)
        return {**prepared, 'instruction_id': 'inst_lin_original', 'message_id': 'msg_actual',
                'event_id': 'event_original', 'trigger_path_id': 'trigger_path_original'}

    def wait(**kwargs):
        env.waits.append(kwargs)
        return {'message': 'WALL_RESULT: {"status":"completed","summary":"Original job done"}'}

    monkeypatch.setattr(workflows.WorkflowBindings, 'trigger', trigger)
    monkeypatch.setattr(wall, '_observe_result', wait)
    env.job = wall.action({'action': 'analyse'}, 'owner')['job']
    return env


@pytest.mark.parametrize('mode,expected', [('submitted', 'completed'), ('pending', 'preparing'), ('not_submitted', 'failed')])
def test_real_handoff_preparation_and_returned_receipt_survive_wall_storage(submission, mode, expected):
    submission.mode = mode
    wall._run_job(submission.job['id'])
    saved = wall._read_state()['jobs'][submission.job['id']]
    assert saved['status'] == expected
    assert len(submission.triggers) == 1
    assert saved['request_id'] == submission.triggers[0]
    assert saved['instruction_id'] == 'inst_lin_original'
    if mode == 'submitted':
        assert saved['message_id'] == submission.waits[0]['message_id'] == 'msg_actual'
        assert saved['message_id'] != saved['request_id']
        assert saved['trigger_path_id'] == 'trigger_path_original'
    else:
        assert not saved.get('message_id') and not submission.waits
        assert saved['submission_error']['code'] == 'instruction.interrupted'


@pytest.mark.parametrize('cancel', [False, True])
def test_restart_observes_original_pending_submission_without_redelivery(submission, monkeypatch, cancel):
    submission.mode = 'pending'
    wall._run_job(submission.job['id'])
    original = wall._read_state()['jobs'][submission.job['id']]
    observations, cancellations = [], []

    def resolve(*, actor, handle):
        assert actor == 'owner' and handle['request_id'] == original['request_id']
        observations.append(handle)
        return workflows.submission_handle(original, state='pending' if len(observations) == 1 else 'submitted',
                                           message_id='msg_recovered')

    monkeypatch.setattr(resident_handoff, 'resolve_invocation_submission', resolve)
    monkeypatch.setattr(resident_handoff, 'cancel_resident_invocation', lambda *args: cancellations.append(args))
    if cancel:
        wall.action({'action': 'stop', 'job_id': submission.job['id']}, 'owner')
    wall._run_job(submission.job['id'])
    assert wall._read_state()['jobs'][submission.job['id']]['status'] == 'preparing'
    assert not submission.waits and not cancellations
    wall._run_job(submission.job['id'])
    saved = wall._read_state()['jobs'][submission.job['id']]
    assert len(submission.triggers) == 1 and len(observations) == 2
    assert saved['status'] == ('cancelled' if cancel else 'completed')
    if cancel:
        assert cancellations == [(BINDING['resident_id'], 'owner', 'msg_recovered')]
        assert not submission.waits
    else:
        assert submission.waits[0]['message_id'] == 'msg_recovered'


def test_admission_failure_rolls_back_wall_job(wall_project, monkeypatch):
    from management_common.tasks import store as queue
    enqueue = queue.enqueue

    def fail(connection, **values):
        enqueue(connection, **values)
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(queue, "enqueue", fail)
    with pytest.raises(RuntimeError, match="queue unavailable"):
        wall.action({"action": "analyse"}, "owner")
    with wall_store.database().read() as c:
        assert not c.execute("SELECT id FROM wall_jobs").fetchall()
        assert not c.execute(f"SELECT task_id FROM {wall_store.job_tasks.table()} WHERE kind=%s",
                             (wall.JOB_KIND,)).fetchall()


def test_cold_handler_checks_original_input_then_expires_once(wall_project, monkeypatch):
    from management_portal.features.registry import contributions

    registered = {}
    monkeypatch.setattr(wall.business_tasks, "register",
                        lambda kind, run, expire: registered.update({kind: (run, expire)}), raising=False)
    dict(contributions("business_tasks.handlers"))["wall"]()
    run, expire = registered["wall-job"]
    job = wall.action({"action": "analyse"}, "owner")["job"]
    wall._patch_job(job["id"], status="running", resident_id=BINDING["resident_id"], message_id="msg_original")
    calls = []

    def observe(**identity):
        calls.append(identity["message_id"])
        return {"input_state": {"state": "running"}, "result": None}

    monkeypatch.setattr(resident_handoff, "observe_invocation", observe)
    assert run(job["id"], {}) > 0
    assert calls == ["msg_original"]
    expire(job["id"], {}, "deadline exceeded")
    saved = wall._state_store().read_job(job["id"])
    assert saved["status"] == "failed" and saved["error"] == "deadline exceeded"
    expire(job["id"], {}, "duplicate")
    assert run(job["id"], {}) is None
    assert wall._state_store().read_job(job["id"]) == saved


def test_expiry_fences_late_result(wall_project, monkeypatch):
    job = wall.action({"action": "analyse"}, "owner")["job"]
    wall._patch_job(job["id"], status="running", resident_id=BINDING["resident_id"], message_id="msg_original")

    def late(**_):
        wall._expire_job(job["id"], {}, "deadline exceeded")
        return {"result": {"message": 'WALL_RESULT: {"status":"completed","summary":"late"}'}}

    monkeypatch.setattr(resident_handoff, "observe_invocation", late)
    assert wall._run_job(job["id"], {}) is None
    saved = wall._state_store().read_job(job["id"])
    assert saved["status"] == "failed" and saved["error"] == "deadline exceeded"


def test_migrate_all_wall_history(wall_project):
    from scripts.migrations.unified_tasks_wall import migrate
    from management_common.tasks.store import read_task

    with wall_store.database().transaction() as c, c.raw.transaction(force_rollback=True):
        c.execute("ALTER TABLE wall_jobs ADD COLUMN actor text, ADD COLUMN status text, ADD COLUMN submission_state text, "
                  "ADD COLUMN created_at timestamptz, ADD COLUMN error text, ADD COLUMN cancel_requested boolean")
        for status in (*sorted(wall.ACTIVE), "blocked", "completed", "failed", "cancelled", "error"):
            c.execute("INSERT INTO wall_jobs(id, action, project, actor, request_id, status, submission_state, "
                      "created_at,error,cancel_requested) VALUES (%s,'analyse','portal','owner',%s,%s,'pending',"
                      "to_timestamp(100),'original',true)", (status, "request-" + status, status))
        c.execute("INSERT INTO wall_jobs(id,status) VALUES ('unknown','invalid')")
        with pytest.raises(ValueError, match="Unknown WALL status"):
            migrate(c.raw)
        assert c.execute("SELECT status FROM wall_jobs WHERE id='unknown'").fetchone()
        assert not read_task(c, wall.JOB_KIND, "blocked")
        c.execute("DELETE FROM wall_jobs WHERE id='unknown'")
        task_table = wall_store.job_tasks.table()
        c.execute(f"""INSERT INTO {task_table}(kind,task_id,owner_service,actor,payload,deadline_at,attempts)
                      VALUES (%s,'running','Web','different-actor','{{}}'::jsonb,to_timestamp(7200),4)""", (wall.JOB_KIND,))
        with pytest.raises(ValueError, match="Conflicting WALL task identity"):
            migrate(c.raw)
        c.execute(f"UPDATE {task_table} SET actor='' WHERE kind=%s AND task_id='running'", (wall.JOB_KIND,))
        assert migrate(c.raw) == 9
        assert migrate(c.raw) == 0
        jobs = wall_store.WallState().read()["jobs"]
        for key, job in jobs.items():
            assert job["status"] == key and job["request_id"] == "request-" + key
            assert job["cancel_requested"] and job["submission_state"] == "pending"
            task = read_task(c, wall.JOB_KIND, key)
            assert task["actor"] == "owner" and task["subject"] == "portal"
            assert task["state"] == wall_store.job_tasks.TERMINAL.get(key, "queued")
            assert task["deadline_at"].timestamp() == (7200 if key == "running" else 86500)
            if key == "running":
                assert task["attempts"] == 4
        assert wall_store.job_tasks.FIELDS.isdisjoint(dict(c.execute("SELECT * FROM wall_jobs LIMIT 1").fetchone()))


def test_stop_reconciles_original_submission_after_scanner_settles_job(submission, monkeypatch):
    from management_common.tasks import store
    from management_portal.resources.business_tasks_runtime import Scanner
    from management_portal.features.wall.job_tasks import table

    submission.mode = "pending"
    job_id = submission.job["id"]
    wall._run_job(job_id)
    original = wall._state_store().read_job(job_id)
    wall.action({"action": "stop", "job_id": job_id}, "owner")
    resolved, cancelled = [], []

    def resolve(*, actor, handle):
        resolved.append((actor, handle["request_id"]))
        return {**handle, "message_id": "msg_accepted", "submission_state": "submitted"}

    monkeypatch.setattr(resident_handoff, "resolve_invocation_submission", resolve)
    monkeypatch.setattr(resident_handoff, "cancel_resident_invocation", lambda *args: cancelled.append(args))
    scanner = Scanner({wall.JOB_KIND: (wall._run_job, wall._expire_job)})
    scanner._scan()
    for _, worker in scanner.workers:
        worker.join(timeout=5)
    with store.database().read() as c:
        rows = dict((r["task_id"], r["state"]) for r in c.execute(
            f"SELECT task_id,state FROM {table()} WHERE kind=%s", (wall.JOB_KIND,)))
    assert rows == {job_id: "cancelled", job_id + ":stop": "succeeded"}
    recovered = wall._state_store().read_job(job_id)
    assert recovered["message_id"] == "msg_accepted" and recovered["submission_state"] == "submitted"
    assert resolved == [("owner", original["request_id"])]
    assert cancelled == [(BINDING["resident_id"], "owner", "msg_accepted")]
    assert len(submission.triggers) == 1


@pytest.mark.parametrize("condition", ["expired_lease", "passed_deadline", "same_owner_takeover", "expiry_takeover"])
def test_old_attempt_cannot_publish_result(wall_project, condition):
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.wall.job_tasks import table

    job = wall.action({"action": "implement", "block": "plan.md#plan"}, "owner")["job"]
    record = wall.project("portal", "owner")
    source = wall_project / "plan.md"
    original = source.read_bytes()

    def claim(c, expired=False):
        return store.claim_one(c, "web-process", wall.JOB_KIND, job["id"], owner_service="Web",
                               lease_seconds=60, expired=expired)

    with store.database().transaction() as c:
        old = claim(c)
        field = "deadline_at" if condition == "passed_deadline" else "lease_until"
        c.execute(f"UPDATE {table()} SET {field}=clock_timestamp()-interval '1 second' "
                  "WHERE kind=%s AND task_id=%s", (wall.JOB_KIND, job["id"]))
        if condition == "expiry_takeover":
            c.execute(f"UPDATE {table()} SET deadline_at=lease_until WHERE kind=%s AND task_id=%s",
                      (wall.JOB_KIND, job["id"]))
        if condition.endswith("takeover"):
            new = claim(c, expired=condition == "expiry_takeover")
            assert new["attempts"] == old["attempts"] + 1
    with attempt_scope(old):
        with pytest.raises(RuntimeError, match="WALL task lease lost"):
            wall._finish(record, job, {"status": "completed", "summary": "late"})
        with pytest.raises(RuntimeError, match="WALL task lease lost"):
            wall._patch_job(job["id"], message_id="msg_late", summary="late")
    assert source.read_bytes() == original
    assert not (wall_project / ".wall/dev.md").exists()
    current = wall._state_store().read_job(job["id"])
    assert not current.get("message_id") and not current.get("summary")
    if condition == "same_owner_takeover":
        with attempt_scope(new):
            wall._finish(record, job, {"status": "completed", "summary": "current"})
        assert wall._state_store().read_job(job["id"])["summary"] == "current"
    if condition == "expiry_takeover":
        with attempt_scope(new):
            wall._expire_job(job["id"], {}, "deadline exceeded")
        assert wall._state_store().read_job(job["id"])["error"] == "deadline exceeded"


def test_expired_stop_attempt_cannot_write_receipt_or_cancel(submission, monkeypatch):
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.wall.job_tasks import table

    submission.mode = "pending"
    job_id = submission.job["id"]
    wall._run_job(job_id)
    wall.action({"action": "stop", "job_id": job_id}, "owner")
    stop_id = job_id + ":stop"
    with store.database().transaction() as c:
        old = store.claim_one(c, "first", wall.JOB_KIND, stop_id, owner_service="Web", lease_seconds=60)
        c.execute(f"UPDATE {table()} SET lease_until=clock_timestamp() WHERE kind=%s AND task_id=%s",
                  (wall.JOB_KIND, stop_id))
        assert store.claim_one(c, "second", wall.JOB_KIND, stop_id, owner_service="Web", lease_seconds=60)
    monkeypatch.setattr(resident_handoff, "resolve_invocation_submission",
                        lambda *, actor, handle: {**handle, "message_id": "msg_resolved"})
    monkeypatch.setattr(resident_handoff, "cancel_resident_invocation", lambda *_: pytest.fail("stale cancellation"))
    with attempt_scope(old):
        for handle in (old["payload"]["handle"], {**old["payload"]["handle"], "message_id": "msg_known"}):
            with pytest.raises(RuntimeError, match="WALL task lease lost"):
                wall._run_job(stop_id, {**old["payload"], "handle": handle})
    assert not wall._state_store().read_job(job_id).get("message_id")


def test_lease_expires_while_waiting_for_result_file(wall_project, monkeypatch):
    from contextlib import contextmanager
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.wall.job_tasks import table

    job = wall.action({"action": "implement", "block": "plan.md#plan"}, "owner")["job"]
    record = wall.project("portal", "owner")
    with store.database().transaction() as c:
        attempt = store.claim_one(c, "web", wall.JOB_KIND, job["id"], owner_service="Web", lease_seconds=60)
    lock = wall.exclusive_file_lock

    @contextmanager
    def expire_after_file_lock(path):
        with lock(path):
            if path.name.startswith("markdown-"):
                with wall._state_store().transaction() as c:
                    c.execute(f"UPDATE {table()} SET lease_until=clock_timestamp() WHERE kind=%s AND task_id=%s",
                              (wall.JOB_KIND, job["id"]))
            yield

    monkeypatch.setattr(wall, "exclusive_file_lock", expire_after_file_lock)
    with attempt_scope(attempt), pytest.raises(RuntimeError, match="WALL task lease lost"):
        wall._finish(record, job, {"status": "completed", "summary": "late"})
    assert not (wall_project / ".wall/dev.md").exists()
    assert not wall._state_store().read_job(job["id"]).get("summary")
