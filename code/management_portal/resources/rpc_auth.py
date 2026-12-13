from __future__ import annotations
from management_common.runtime_configuration import configuration
from .society_facts import SOCIETY_FACT_METHODS


from management_common.rpc_auth import load_rpc_signing_key, sign_rpc_auth


# Bringing the active scheme's instance up to date needs every object ResourceService
# knows; SocietyService requests it through permission.prepare.
PERMISSION_RPC_METHODS = frozenset({"permission.prepare"})
DOMAIN_PROJECTION_METHODS = frozenset({"resource.content_changes.settle_terminal", "resource.content_changes.committed", "resource.collaboration.sync", "resource.collaboration.sync-many"})
WEB_PROJECTION_METHODS = frozenset({"resource.personal_entry_candidates", "resource.disk_workspace_paths"})
KNOWLEDGE_RPC_METHODS = frozenset({
    "resource.delete_knowledge_detail",
    "resource.knowledge_graph",
    "resource.article_knowledge_item",
    "resource.catalog_search",
    "resource.update_detail_file",
})
RPC_ACTOR_METHODS = frozenset(
    {
        "resource.query",
        "resource.suggest",
        "resource.get",
        "resource.resolve",
        "resource.reference",
        "resource.principal_favorites",
        "resource.references",
        "resource.read_content",
        "resource.list_files",
        "resource.open_content",
        "resource.read_content_range",
        "resource.register",
        "resource.update",
        "resource.execution_content_changes",
        "resource.unregister",
        "resource.create_knowledge_file",
        "resource.update_knowledge_file_name",
        "resource.move_knowledge_items",
        "resource.resume_scoped_project_deletion",
        "resource.resume_project_deletion_effects",
        "resource.cleanup_deleted_resources",
        "state.apply_deletion_cleanup",
        "resource.check_device_ssh",
        "resource.update_device_ssh_credential",
        "resource.delete_device_ssh_credential",
        "resource.run_device_command",
        "resource.update_workbench_page",
        "resource.update_workbench_reverse_plan",
        "resource.collaboration.workspace_id_for_path",
        "instruction.execute",
    }
) | PERMISSION_RPC_METHODS | DOMAIN_PROJECTION_METHODS | frozenset(SOCIETY_FACT_METHODS) | WEB_PROJECTION_METHODS | KNOWLEDGE_RPC_METHODS


def rpc_auth_required() -> bool:
    return configuration().owns_service('resource')
