from management_common.state.registry import StateDeclaration, Table

STATE = StateDeclaration("research-map", (
    Table("research_map.maps", "business", "keep", ("lineage_id", "installed_at", "installed_by")),
    Table("research_map.directions", "business", "keep"),
    Table("research_map.notes", "business", "keep"),
    Table("research_map.revisions", "history", "keep"),
))
