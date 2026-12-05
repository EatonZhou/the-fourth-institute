"""Durable state and distribution policies owned by this domain."""
from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from management_common.state.registry import StateDeclaration


STATE = StateDeclaration(
    "test_framework",
    tasks={
        "tau-input-cancellation": TaskKind("Web", timedelta(hours=24)),
    },
)
