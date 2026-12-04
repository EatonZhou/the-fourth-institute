"""Offline Web cutover. Supply an isolated or stopped instance's dict_row connection."""
from . import unified_tasks_notice, unified_tasks_wall, unified_tasks_workbench


def migrate(connection):
    with connection.transaction():
        return {
            "notice_board": unified_tasks_notice.migrate(connection),
            "wall": unified_tasks_wall.migrate(connection),
            "workbench": unified_tasks_workbench.migrate(connection),
        }
