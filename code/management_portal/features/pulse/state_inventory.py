"""Durable state and distribution policies owned by this domain."""
from management_common.state.registry import StateDeclaration, Table


STATE = StateDeclaration(
    "pulse",
    tables=(
        Table("portal_pulse.publications", "history", "clear"),
    ),

)
