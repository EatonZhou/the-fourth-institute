"""Typed targets of installed Workbench versions, pending role requests and generation records."""
from management_common.state.derived import Reference, cleanup

RULES = (
    Reference('workbenches.generations', 'workbench', 't.workbench_id=d.resource_id'),
    Reference('workbenches.binding_targets', 'resident', "t.kind='residents' AND t.target_id=d.resource_id"),
    Reference('workbenches.binding_targets', 'node', "t.kind='events' AND t.target_id=d.resource_id"),
    Reference('workbenches.bindings', 'lineage', 't.lineage_id=d.resource_id'),
    Reference('workbenches.role_requests', 'lineage', 't.lineage_id=d.resource_id'),
    Reference('workbenches.preferences', 'user', 't.actor=d.resource_id'),
    Reference('workbenches.role_requests', 'user', 't.actor=d.resource_id'),
)


def cleanup_objects(objects, cause):
    cleanup(RULES, objects)
