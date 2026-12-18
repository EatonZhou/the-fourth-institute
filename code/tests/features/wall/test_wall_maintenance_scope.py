"""WALL admits each due occurrence and its successor in one transaction."""
import pytest
from management_common.tasks import store as tasks
from management_portal.features.wall import backend as wall, schedules
from tests.support.wall_test_support import wall_project


def pending():
    with tasks.database().read() as conn:
        return tasks.list_tasks(conn, kind=schedules.KIND, unfinished=True)


def test_schedule_claim_respects_latest_switch_deletion_and_due_time(wall_project):
    config = {"enabled": True, "interval_minutes": 10}
    wall.automation(config, "owner")
    first, = pending()
    wall.automation(config, "owner")
    assert [task["task_id"] for task in pending()] == [first["task_id"]]
    wall.automation({"enabled": False}, "owner")
    wall._run_schedule(first["task_id"], first["payload"])
    assert not pending() and not wall._read_state()["jobs"]
    wall.automation(config, "owner")
    expired, = pending()
    wall._expire_schedule(expired["task_id"], expired["payload"], "expired")
    replacement, = pending()
    assert replacement["task_id"] != expired["task_id"] and not wall._read_state()["jobs"]
    wall._run_schedule(replacement["task_id"], replacement["payload"])
    successor, = pending()
    assert successor["next_attempt_at"] > replacement["next_attempt_at"]
    assert wall._run_schedule(successor["task_id"], successor["payload"]) > 0
    assert len(wall._read_state()["jobs"]) == 1


def test_project_contention_returns_busy_and_releases_lock(wall_project, monkeypatch):
    from management_portal.features.wall.store import ProjectBusy, project_lock
    with project_lock("portal"):
        with pytest.raises(ProjectBusy, match="正在处理"):
            wall.action({"action": "verify"}, "owner")
        with project_lock("another-project"):
            pass
    job = wall.action({"action": "verify"}, "owner")["job"]
    wall._patch_job(job["id"], status="running", resident_id="resident_0123456789ab", message_id="input")
    monkeypatch.setattr(wall, "_observe_result", lambda **_: {"message": 'WALL_RESULT: {"status":"completed"}'})
    with project_lock("portal"):
        assert wall._run_job(job["id"]) == 5
        assert wall._state_store().read_job(job["id"])["message_id"] == "input"
    assert wall._run_job(job["id"]) is None
    assert wall._state_store().read_job(job["id"])["status"] == "completed"


def test_view_and_mutations_do_not_materialize_other_projects_or_viewers(wall_project, monkeypatch):
    from management_common.postgres.database import PostgresConnection
    from management_portal.features.wall import replay_views

    wall._scan(wall.project("portal", "owner"), "owner")
    point = wall.board("portal", "owner")["blocks"][0]
    binding = wall._discussion_key("portal", point["id"], "owner")

    def seed(data):
        data["projects"]["other"] = {**data["projects"]["portal"], "id": "other"}
        data["discussions"].update({binding: {"resident_id": "own"},
                                    "unrelated": {"resident_id": "elsewhere", "project": "other"}})
        for key, actor in [("other", "owner"), ("portal", "bob")]:
            data["jobs"][actor] = {"actor": actor, "project": key, "block": "", "action": "verify",
                                   "status": "running", "message": "private"}

    wall._change(seed)
    execute = PostgresConnection.execute
    jobs, discussions, projects = [], [], []

    def measure(self, *args, **kwargs):
        result = execute(self, *args, **kwargs)
        fields = {col.name for col in result.description or ()}
        if {"action", "block", "message"} <= fields:
            jobs.append(result.rowcount)
        if "binding_key" in fields:
            discussions.append(result.rowcount)
        if {"schedules", "root"} <= fields:
            projects.append(result.rowcount)
        return result

    monkeypatch.setattr(PostgresConnection, "execute", measure)
    with monkeypatch.context() as stable:
        stable.setattr(wall.reading_state, "lock_data", lambda *_: pytest.fail("stable refresh tried to write"))
        board = wall.board("portal", "owner")
        assert not board["jobs"] and board["blocks"][0]["resident_id"] == "own"
        assert wall.board("portal", "owner", known_signature=board["signature"])["unchanged"]
        assert wall.block("portal", point["id"], "owner")["block"]["resident_id"] == "own"
    assert jobs == [0, 0, 0] and discussions == [1, 1, 1]
    wall.automation({"enabled": False}, "owner")
    assert len(jobs) == 3 and len(discussions) == 3
    args = {"project": "portal", "action": "verify"}
    receipt = wall.action(args, "owner")
    assert wall.action(args, "owner")["job"]["id"] == receipt["job"]["id"]
    assert replay_views.view("ApplyWallAction", receipt, "owner", args)["job"]["id"] == receipt["job"]["id"]
    assert jobs[-3:] == [0, 1, 1]
    assert max(projects) == 1 and len(discussions) == 3
    assert wall._state_store().read_job("bob")["message"] == "private"
    assert wall._state_store().read_job("owner")["message"] == "private"
