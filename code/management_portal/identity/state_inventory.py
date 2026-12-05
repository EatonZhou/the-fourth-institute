"""Durable state and distribution policies owned by this domain."""
from management_common.state.registry import StateDeclaration, Table


STATE = StateDeclaration(
    "presentation",
    tables=(
        Table("portal_avatars.avatars", "business", "clear"),
        Table("portal_ui.associations", "business", "clear"),
        Table("portal_ui.favorites", "business", "clear"),
    ),

)
