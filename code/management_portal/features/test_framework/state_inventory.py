"""Durable state and distribution policies owned by this domain."""
from management_common.state.registry import StateDeclaration


STATE = StateDeclaration(
    "test_framework",
    tasks=("tau-input-cancellation",),
)
