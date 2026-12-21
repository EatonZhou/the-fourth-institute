from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

SOCIETY_SERVICE_SCHEMA = "tfi.society-service"


@dataclass(frozen=True)
class Operation:
    """Domain-owned RPC semantics, independent of transport and argument order.

    owner scope delegates transactions (including multi-target ones) to the handler.
    Other scopes select an aggregate from an explicitly named bound argument.
    Notifications always originate in committed domain writes, never RPC inference.
    ``in_process`` reads run in the service process instead of the read pool,
    for reads that use process-wide resources or complete a cross-service call
    initiated by a read worker.
    """

    mode: str
    authority: str
    scope: str = "owner"
    target: str = ""
    result: str = ""
    implementation: str = field(kw_only=True)
    in_process: bool = field(default=False, kw_only=True)

    def target_id(self, arguments: Mapping[str, Any]) -> str:
        if not self.target:
            return ""
        value: Any = arguments
        for part in self.target.split("."):
            if not isinstance(value, Mapping) or part not in value:
                raise ValueError(f"missing RPC scope argument: {self.target}")
            value = value[part]
        if not isinstance(value, str):
            raise ValueError(f"RPC scope argument must be a string: {self.target}")
        return value.strip()


def _catalog(*groups: tuple[Operation, str]) -> dict[str, Operation]:
    result: dict[str, Operation] = {}
    for operation, names in groups:
        for name in names.split():
            if name in result:
                raise RuntimeError(f"duplicate RPC operation: {name}")
            result[name] = operation
    return result


# The sole operation inventory: no name heuristic or positional/payload scan.
DOMAIN_OPERATIONS = {
    "resident": _catalog(
        (Operation('write', 'resident', implementation='management_portal.society_service.resident.work_recovery'), """
            prepare_provider_runtime_update
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.policy_facts', in_process=True), """
            is_resident_input_open is_resident_input_open_for_issuer
        """),
        # GetInputState may wait for Execution from a Society read worker.
        # Its authorization and association lookups cannot wait for another worker.
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.input_diagnostics', in_process=True), """
            resolve_input_execution
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.directory_domain'), """
            get_resident_session_projection
        """),
        # Explicit resource history is authorized by ResourceService and may
        # outlive both active membership and the Lineage itself. Its canonical
        # reads own their snapshot; never require a live mutation aggregate.
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.directory_domain'), """
            get_resident_resource_projection
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.workspace_domain'), """
            resident_deletion_complete resolve_resident_identities
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.workspace_domain'), """
            resolve_resident_identity
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.restart_domain'), """
            get_resident_restart_options get_resident_runtime_route get_resident_automatic_catalog
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.watchboard_domain'), """
            get_resident_watchboard
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.protocol'), """
            get_resident_conversation_snapshot get_resident_state get_resident_events get_resident_input_state
            get_resident_message get_resident_artifact
        """),
        (Operation('read', 'resident', 'resident', 'resident_id', 'resident', implementation='management_portal.society_service.resident.protocol'), """
            get_resident
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.intake_domain'), """
            get_account_resident_summary
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.directory_domain'), """
            list_resident_forward_targets list_resident_conversation_activity list_resident_mailbox_identities
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.protocol'), """
            get_resident_states get_resident_list_states
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.user_pending_questions'), """
            list_user_pending_requests
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident.access'), """
            filter_visible_resident_ids
        """),
        (Operation('write', 'resident', 'resident', 'resident_id', implementation='management_portal.society_service.resident.protocol'), """
            cancel_resident_service_input
        """),
        (Operation('write', 'resident', implementation='management_portal.society_service.resident.protocol'), """
            ensure_family_reviewers
        """),
        # Resident discovery (resident_context): searches use the embedding
        # model held by the service process.
        (Operation('read', 'resident', implementation='management_portal.society_service.resident_context.domain', in_process=True), """
            search_residents resident_routing_candidates
        """),
        (Operation('read', 'resident', implementation='management_portal.society_service.resident_context.domain'), """
            search_resident_directory get_resident_contexts
        """),
        (Operation('write', 'resident', implementation='management_portal.society_service.resident_context.domain'), """
            request_resident_summary_rebuild
        """),
    ),
    "workspace": _catalog(
        (Operation('read', 'workspace', implementation='management_portal.society_service.workspace_domain'), """
            get_workspace_link_file resolve_workspace_link_file_path resolve_workspace_pasted_image
        """),
        (Operation('write', 'workspace', implementation='management_portal.society_service.workspace_domain'), """
            save_workspace_attachment save_workspace_pasted_image
        """),
    ),
    "project": _catalog(
        (Operation('read', 'project', implementation='management_portal.society_service.project_domain'), """
            validate_project_deletion project_teams
        """),
        (Operation('write', 'project', implementation='management_portal.society_service.project_domain'), """
            delete_project rename_project
        """),
    ),
    "lineage": _catalog(
        (Operation("write", "lineage", implementation='management_portal.society_service.script_runs.worker'),
         "delete_scoped_script_run"),
        (Operation("write", "lineage", implementation='management_portal.society_service.lineage.domain'),
         "register_provider_validation"),
        (Operation("write", "lineage", implementation='management_portal.society_service.validation_timeouts'),
         "set_validation_stage finish_validation"),
        (Operation('read', 'lineage', in_process=True, implementation='management_portal.society_service.isa.definition'), """
            describe_lineage_change_permissions
        """),
        (Operation('read', 'lineage', implementation='management_portal.society_service.lineage.reads'), """
            get_family_resource_projection
        """),
        (Operation('read', 'lineage', 'lineage', 'lineage_id', implementation='management_portal.society_service.lineage.state'), """
            authorize_lineage_resident_principal
        """),
        (Operation('read', 'lineage', 'lineage', 'lineage_id', implementation='management_portal.society_service.lineage.reads'), """
            get_lineage_resource_projection get_lineage_program_resource_projection
            get_lineage_node_metadata
        """),
        (Operation('read', 'lineage', 'lineage', 'lineage_id', 'lineage_graph', implementation='management_portal.society_service.lineage.reads'), """
            get_lineage
        """),
        (Operation('read', 'lineage', 'lineage', 'lineage_id', 'message_counts', implementation='management_portal.society_service.lineage.reads'), """
            get_node_message_counts
        """),
        (Operation('read', 'lineage', implementation='management_portal.society_service.lineage.reads'), """
            get_lineage_monitor_definitions list_lineages get_scope_members list_lineage_human_notifications list_resident_discovery_catalog
            list_removed_discovery_residents
        """),
        (Operation('read', 'lineage', implementation='management_portal.society_service.lineage.domain'), """
            list_principal_hierarchy
        """),
        (Operation('write', 'resident', 'lineage', 'lineage_id', implementation='management_portal.society_service.lineage.resident_nodes'), """
            create_lineage_resident
        """),
        # Creates (and, with a deleted account, deletes) the User's personal Lineage; its domain serializes per User.
        (Operation('write', 'lineage', implementation='management_portal.society_service.lineage.domain'), """
            ensure_personal_ama delete_personal_ama ensure_personal_assistant provision_project_principal retry_lineage_projections
        """),
    ),
    "projection": _catalog(
        (Operation('read', 'projection', in_process=True, implementation='management_portal.society_service.permission_facts_projection'), """
            list_permission_resident_workspaces
        """),
        (Operation('read', 'projection', implementation='management_portal.society_service.status_projection'), """
            collect_active_agents collect_resident_usage read_context
        """),
    ),
    "service_invocation": _catalog(
        (Operation('read', 'service_invocation', implementation='management_portal.society_service.service_invocation_domain'), """
            read_plan
        """),
        # Observation reconciles durable state/cancellation, even for get_*.
        (Operation('write', 'service_invocation', implementation='management_portal.society_service.service_invocation_domain'), """
            prepare_batches submit_batch get_batch get_invocation cancel_invocation fail_invocation
        """),
    ),
}

DOMAIN_METHODS = {domain: frozenset(operations) for domain, operations in DOMAIN_OPERATIONS.items()}


def operation_contract(domain: str, method: str) -> Operation:
    try:
        return DOMAIN_OPERATIONS[domain][method]
    except KeyError:
        raise ValueError(f"unsupported SocietyService call: {domain}.{method}") from None
