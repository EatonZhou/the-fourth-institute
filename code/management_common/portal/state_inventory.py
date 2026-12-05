"""Durable state and distribution policies owned by this domain."""
from management_common.state.registry import StateDeclaration, Table


STATE = StateDeclaration(
    "release-events",
    tables=(
        Table("portal_release_events.publications", "history", "clear"),
    ),

)
