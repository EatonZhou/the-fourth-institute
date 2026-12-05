"""SocietyService consequences of a committed Resident deletion."""
from ..resident_context.store import ResidentContextStore
from ..workflow.workflow_bindings_store import get_workflow_binding_store
from .hatg_credentials import cleanup_credential_files
from .lifecycle_steps_domain import acknowledge_execution, release_binding


def cleanup_deleted_residents(objects, cause):
    """Run the frozen session effects before the execution owner discards bindings."""
    ids = [item["resource_id"] for item in objects]
    for item in objects:
        effects = item.get("cleanup", {})
        operation_id = f"{cause}:{item['resource_id']}"
        if ack := effects.get("execution_ack"):
            acknowledge_execution(operation_id, ack)
        if binding := effects.get("release_binding"):
            if binding["record"]["resident_id"] != item["resource_id"]:
                raise ValueError("Release target differs from deleted Resident")
            release_binding(operation_id, binding)
    get_workflow_binding_store().forget_residents(ids)
    ResidentContextStore().forget_deleted_residents(ids)
    cleanup_credential_files(objects, cause)
    from ..state_inventory import MEMBERSHIP_REFERENCES
    from management_common.state.derived import cleanup
    cleanup(MEMBERSHIP_REFERENCES, objects)
