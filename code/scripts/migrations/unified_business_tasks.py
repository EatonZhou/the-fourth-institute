"""Offline conversion of the Portal task owners in a single PostgreSQL transaction.

The release operator stops writers before applying this migration. The same entry
point is used on an isolated copy during rehearsal. Paper run-file compaction
is a separate resumable operation after the successful relational commit.
"""
from management_common.portal.database import _database_schema
from management_common.tasks import schema
from scripts.migrations import (
    unified_tasks_context, unified_tasks_core, unified_tasks_directory,
    unified_tasks_paper, unified_tasks_scripts, unified_tasks_society,
    unified_tasks_telepus, unified_tasks_web,
)

RETIRED = {
    "paper": ("review_jobs", "reader_translation_delivery"),
    "portal_notice": ("classification_jobs",),
    "semantic_search": ("run_inputs",),
    "resident_context": ("summary_jobs", "embedding_jobs"),
    "script_runs": ("worker_lease",),
    "telepus": ("outbound_queue", "telegram_reply_outbox"),
    "directory_lifecycle": ("cleanup",),
    "society": ("resident_resource_projection_outbox", "resident_delivery_work",
                "resident_execution_release_work", "resident_terminal_outbox", "society_followups"),
    "resource_registry": ("file_change_intents",),
    "tau_cleanup": ("input_cancellations",),
}


def verify(connection):
    result = unified_tasks_core.verify(connection)
    relations = [f'"{_database_schema(owner)}".{name}' for owner, names in RETIRED.items() for name in names]
    remaining = connection.execute(
        "SELECT name FROM unnest(%s::text[]) AS legacy(name) WHERE to_regclass(name) IS NOT NULL",
        (relations,)).fetchall()
    if remaining:
        raise ValueError(f"Legacy task relations remain: {remaining}")
    result["counts"] = connection.execute(
        f"SELECT owner_service,kind,state,count(*) AS count FROM {schema.schema()}.tasks "
        "GROUP BY owner_service,kind,state ORDER BY owner_service,kind,state").fetchall()
    return result


def migrate(connection):
    reports = {}
    with connection.transaction():
        reports["core"] = unified_tasks_core.migrate(connection)
        for name, module in (
            ("context", unified_tasks_context), ("directory", unified_tasks_directory),
            ("telepus", unified_tasks_telepus), ("web", unified_tasks_web),
            ("paper", unified_tasks_paper), ("scripts", unified_tasks_scripts),
            ("society", unified_tasks_society),
        ):
            reports[name] = module.migrate(connection)
        reports["verify"] = verify(connection)
    return reports
