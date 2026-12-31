"""One durable due task for each enabled project schedule."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from management_common.clock import utc_now
from management_common.tasks import store as tasks

KIND = "wall.schedule"


def initial_automation():
    return {"enabled": False, "interval_minutes": 60, "auto_fix": False}


def plans(project):
    return {"analyse": project.get("automation") or {}, **(project.get("schedules") or {})}


def enqueue(conn, project_id, action, plan):
    if not plan.get("enabled") or not plan.get("actor"):
        return
    due = datetime.fromtimestamp(plan.get("last_run", 0), timezone.utc) + timedelta(
        minutes=plan.get("interval_minutes", 60))
    now = utc_now()
    identity = uuid4().hex
    tasks.enqueue(conn, kind=KIND, task_id=identity, subject=project_id, actor=plan["actor"],
                  payload={"project": project_id, "action": action},
                  deadline_at=max(due, now) + timedelta(days=1))
    tasks.record(conn, KIND, identity, values={"next_attempt_at": max(due, now)})


def cancel(conn, project_id, action=None):
    match = tasks.Match(subjects=[project_id], states=tasks.OPEN_STATES,
                        payload_contains={"action": action} if action else None)
    tasks.record(conn, KIND, match=match, terminal="cancelled")
