"""Durable state and distribution policies owned by this domain."""
from dataclasses import replace

from management_common.state.registry import DerivedRows, ObjectKind, Reading, Table
from .watch_state import SOCIETY_STATE as base


# ResourceService removes these rows under the object's deletion fence.
_RESOURCE_DERIVED = (
    DerivedRows("resource_registry.discovery_descriptors", "document_id"),
    DerivedRows("resource_registry.domain_live_records", "document_id"),
    DerivedRows("directory_lifecycle.resource_creations", "resource_id"),
)

from management_common.state.derived import Reference

MEMBERSHIP_REFERENCES = (
    Reference("society.family_membership_versions", "resident", "t.resident_id=d.resource_id"),
)

STATE = replace(
    base,
    references=(*base.references, *MEMBERSHIP_REFERENCES),
    tables=(*base.tables,
        Table("society.application_targets", "business", "keep"),
        Table("society.families", "business", "keep"),
        Table("society.family_residents", "business", "keep"),
        Table("society.function_block_duties", "business", "keep"),
        Table("society.function_block_elements", "business", "keep"),
        Table("society.function_blocks", "business", "keep"),
        Table("society.lineage_components", "business", "keep"),
        Table("society.lineage_edges", "business", "keep"),
        Table("society.lineage_layout_positions", "business", "keep"),
        Table("society.lineage_node_references", "business", "keep"),
        Table("society.lineage_nodes", "business", "keep"),
        Table("society.lineage_shared_state", "business", "keep"),
        Table("society.resident_workspace_bindings", "business", "keep"),
        Table("society.residents", "business", "keep", (
            "backend_route_id", "quota_reserve_override_json", "directory_json", "intake_transition_id",
            "execution_settings_json", "harness_config_json",
        )),
        Table("society.conversation_events", "history", "keep"),
        Table("society.conversation_input_states", "history", "keep"),
        Table("society.conversation_states", "history", "keep"),
        Table("society.trigger_path_steps", "history", "keep"),
        Table("society.lineage_program_work", "runtime", "keep"),
        Table("society.family_chat_inputs", "runtime", "clear"),
        Table("society.family_low_quota_notices", "history", "clear"),
        Table("society.family_relay_entries", "runtime", "clear"),
        Table("society.lineage_handoff_invocations", "business", "keep"),
        Table("society.lineage_handoff_items", "business", "keep"),
        Table("society.lineage_human_notifications", "runtime", "clear"),
        Table("society.wire_delivery_receipts", "runtime", "clear"),
        Table("society.family_chat_preferences", "business", "clear"),
        Table("society.effect_work", "runtime", "clear"),
        Table("society.family_membership_versions", "runtime", "clear"),
        Table("society.input_scopes", "runtime", "clear"),
        Table("society.lineage_meta", "runtime", "clear"),
        Table("society.lineage_move_operations", "runtime", "clear"),
        Table("society.lineage_snapshot_versions", "runtime", "clear"),
        Table("society.resident_creation_operations", "runtime", "clear"),
        Table("society.resident_execution_work", "runtime", "clear"),
        Table("society.resident_mailbox", "runtime", "clear"),
        Table("society.resident_mailbox_progress", "runtime", "clear"),
        Table("society.resident_prepared_inputs", "runtime", "clear"),
        Table("society.resident_sessions", "runtime", "clear"),
        Table("society.user_pending_requests", "runtime", "clear"),
        Table("society.wire_delivery_budgets", "runtime", "clear"),
        Table("society.workspace_handoff_work", "runtime", "clear"),
        Table("society.workspace_move_scopes", "runtime", "clear"),
        Table("society.lineage_resource_projection", "cache", "clear"),
        Table("templates.templates", "business", "keep"),
        Table("templates.builtin_template_sources", "business", "keep"),
        Table("templates.template_store_items", "business", "keep"),
        Table("templates.template_id_redirects", "business", "keep"),
        Table("workbenches.workflow_bindings", "business", "keep"),
        Table("provider_validation.timeouts", "history", "clear"),
        Table("resident_context.work_summary_rounds", "history", "clear"),
        Table("resident_context.residents", "history", "keep", (
            "source_cursor", "source_fingerprint", "message_fingerprint", "message_ids_json", "generation",
            "incremental_generations", "model_version", "account_id", "prompt_version", "stale",
            "last_error", "rebuilt_at", "snapshot_updated_at",
        )),
        Table("resident_context.work_summaries", "history", "keep", ("maintenance",)),
    ),
    reads=(*base.reads, Reading("board:", "entry sequence"),),
    objects=(*base.objects,
        ObjectKind("resident", "society.residents", derived=(
            *_RESOURCE_DERIVED, DerivedRows("portal_identity.agent_tokens", "agent_id"),
            DerivedRows("permission.user_authorizations", "resident_id"),
            DerivedRows("execution_runtime.execution_actor_dispatch_state", "actor"),
            DerivedRows("portal_ui.conversation_states", "actor"),
            DerivedRows("portal_ui.conversation_states", "conversation_key", object_prefix="resident"),
            DerivedRows("society.resident_creation_operations", "operation_json", json_key="resident_id"),
            DerivedRows("resident_context.work_summaries", "resident_id"),
            DerivedRows("resident_context.work_summary_rounds", "resident_id"),
            DerivedRows("resident_context.residents", "resident_id"),
            DerivedRows("workbenches.workflow_bindings", "resident_id"),
        ), explicit_delete=("society.resident_creation_operations",), cascade=tuple("society." + table for table in (
            "resident_workspace_bindings", "family_residents", "resident_execution_work", "application_targets",
            "family_chat_inputs", "family_chat_preferences", "family_relay_entries", "input_scopes",
            "resident_mailbox", "resident_mailbox_progress", "resident_prepared_inputs", "resident_sessions",
        ))),
        ObjectKind("lineage", "society.lineages", derived=(
            *_RESOURCE_DERIVED,
            DerivedRows("portal_ui.conversation_states", "conversation_key", object_prefix="notification"),
            DerivedRows("workbenches.workflow_bindings", "lineage_id"),
        ), cascade=tuple("society." + table for table in (
            "lineage_nodes", "lineage_edges", "lineage_node_references", "function_blocks", "lineage_snapshot_versions",
            "lineage_layout_positions", "families", "lineage_program_work", "effect_work",
            "lineage_move_operations", "resident_creation_operations", "resident_mailbox_progress",
            "lineage_shared_state", "lineage_human_notifications", "lineage_resource_projection", "lineage_snapshot_versions",
            "workspace_handoff_work", "application_targets", "wire_delivery_budgets",
            "wire_delivery_receipts", "family_relay_entries",
        ))),
        *(ObjectKind(kind, "society.lineage_nodes", cascade=(
            "society.lineage_node_references", "society.lineage_components", "society.lineage_edges",
            "society.function_blocks", "society.blackboard_entries",
        )) for kind in ("node", "blackboard")),
        ObjectKind("function_block", "society.function_blocks", cascade=(
            "society.function_block_duties", "society.function_block_elements",
        )),
        ObjectKind("edge", "society.lineage_edges", cascade=(
            "society.lineage_edges", "society.lineage_handoff_invocations", "society.lineage_handoff_items",
        ), explicit_delete=("society.workspace_handoff_work",), derived=(
            DerivedRows("society.wire_delivery_budgets", "wire_id"),
            DerivedRows("society.wire_delivery_receipts", "wire_id"),
        )),
        ObjectKind("template", "templates.templates"),
        ObjectKind("family", "society.families", derived=_RESOURCE_DERIVED, cascade=("society.family_membership_versions", "society.family_residents")),
    ),
    tasks=(*base.tasks, "society.registration_compensation", "society.discard_branch",
           "society.workspace_document", "society.workspace_transfer", "society.resident_context_cleanup",
           "provider.validation_deadline", "society.collaboration_projection", "society.effect_cleanup",
           "society.family_input_duty", "society.family_recovery_notice", "society.question_repair",
           "resource-fork-creation", "resource-lineage-creation", "society.followup",
           "society.resident_terminal", "resident-summary", "society.resident_projection",
           "society.resident_delivery", "society.resident_execution_release",
           "directory-cleanup.society", "deletion-cleanup.society"),
)
