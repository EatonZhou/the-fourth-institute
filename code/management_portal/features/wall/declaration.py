from management_common.state.registry import Notification, ObjectKind, Reading, StateDeclaration, Table

STATE = StateDeclaration(
    owner="wall",
    tables=(Table("portal_wall.wall_projects", "business", "keep"),
            Table("portal_wall.wall_jobs", "history", "clear"),
            Table("portal_wall.wall_discussions", "runtime", "clear")),
    objects=(ObjectKind("wall", "portal_wall.wall_projects"),),
    reads=(Reading("wall:", "block digests in reads and reviews"),),
    notifications=(Notification("portal_wall.wall_projects", "wall_schedule", "id",
                                ("automation", "schedules", "deleting")),),
    tasks=("wall-job", "wall.resident_cleanup"),
)
