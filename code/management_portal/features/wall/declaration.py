from datetime import timedelta
from management_common.tasks.kinds import TaskKind
from management_common.state.registry import ObjectKind, Reading, StateDeclaration, Table

from management_common.state.derived import Reference

REFERENCES = (
    Reference("portal_wall.wall_discussions", "resident", "t.resident_id=d.resource_id"),
    Reference("portal_wall.wall_discussions", "lineage", "t.lineage_id=d.resource_id"),
    Reference("portal_wall.wall_jobs", "resident", "t.resident_id=d.resource_id", "resident_id=NULL"),
    Reference("portal_wall.wall_jobs", "lineage", "t.lineage_id=d.resource_id", "lineage_id=NULL"),
    Reference("portal_wall.wall_discussions", "wall", "t.project=d.resource_id"),
)

STATE = StateDeclaration(
    owner="wall",
    tables=(Table("portal_wall.wall_projects", "business", "keep"),
            Table("portal_wall.wall_jobs", "history", "clear"),
            Table("portal_wall.wall_discussions", "runtime", "clear")),
    objects=(ObjectKind("wall", "portal_wall.wall_projects"),),
    references=REFERENCES,
    reads=(Reading("wall:", "block digests in reads and reviews"),),
    tasks={
        "wall-job": TaskKind("Web", timedelta(days=1)),
        "wall.resident_cleanup": TaskKind("Web", timedelta(days=7)),
        "wall.schedule": TaskKind("Web", timedelta(days=1)),
    },
)


def release_jobs(conn, kind, identities):
    """End unfinished work before releasing its deleted execution target."""
    from management_common.tasks import store as tasks
    from .job_tasks import KIND

    if kind not in ("resident", "lineage"):
        raise ValueError("Invalid WALL job target")
    jobs = conn.execute(f"SELECT id FROM wall_jobs WHERE {kind}_id=ANY(%s)", (list(identities),)).fetchall()
    for job in jobs:
        tasks.record(conn, KIND, job["id"], match=tasks.Match(states=tasks.OPEN_STATES),
                     terminal="failed", values={"last_error": "WALL 工作目标已删除"})


def cleanup_references(objects, cause):
    from .store import WallState
    with WallState().transaction() as conn:
        for rule in REFERENCES:
            ids = [obj["resource_id"] for obj in objects if obj["kind"] == rule.kind]
            if ids:
                if rule.table == "portal_wall.wall_jobs":
                    release_jobs(conn, rule.kind, ids)
                rule.mutate(conn, "(SELECT %s::text AS kind, unnest(%s::text[]) AS resource_id)", (rule.kind, ids))
