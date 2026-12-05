from management_common.state.registry import Notification, ObjectKind, Reading, StateDeclaration, Table

from management_common.state.derived import Reference

DISCUSSION_REFERENCES = (
    Reference("portal_wall.wall_discussions", "resident", "t.resident_id=d.resource_id"),
    Reference("portal_wall.wall_discussions", "lineage", "t.lineage_id=d.resource_id"),
    Reference("portal_wall.wall_discussions", "wall", "t.project=d.resource_id"),
)

STATE = StateDeclaration(
    owner="wall",
    tables=(Table("portal_wall.wall_projects", "business", "keep"),
            Table("portal_wall.wall_jobs", "history", "clear"),
            Table("portal_wall.wall_discussions", "runtime", "clear")),
    objects=(ObjectKind("wall", "portal_wall.wall_projects"),),
    references=DISCUSSION_REFERENCES,
    reads=(Reading("wall:", "block digests in reads and reviews"),),
    notifications=(Notification("portal_wall.wall_projects", "wall_schedule", "id",
                                ("automation", "schedules", "deleting")),),
    tasks=("wall-job", "wall.resident_cleanup"),
)


def cleanup_discussions(objects, cause):
    from .store import WallState
    with WallState().transaction() as conn:
        for rule in DISCUSSION_REFERENCES:
            ids = [obj["resource_id"] for obj in objects if obj["kind"] == rule.kind]
            if ids:
                rule.mutate(conn, "(SELECT %s::text AS kind, unnest(%s::text[]) AS resource_id)", (rule.kind, ids))
