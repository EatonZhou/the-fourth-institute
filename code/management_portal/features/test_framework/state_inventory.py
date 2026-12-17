"""Durable state and distribution policies owned by this domain."""
from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from management_common.state.registry import StateDeclaration, Table


STATE = StateDeclaration(
    "test_framework",
    tables=(
        Table("test_framework.team_cleanup", "business", "clear"),
        Table("test_framework.case_state", "business", "clear"),
        Table("test_framework.runs", "business", "clear"),
        Table("test_framework.tau_assignments", "business", "clear"),
        Table("test_framework.release_receipts", "business", "clear"),
    ),
    tasks={
        "tau-input-cancellation": TaskKind("Web", timedelta(hours=24)),
    },
)
