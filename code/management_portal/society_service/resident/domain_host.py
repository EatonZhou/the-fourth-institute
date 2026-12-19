from __future__ import annotations

from .. import resident_quota_intake
from . import execution_work, input_recovery, mailbox
from pathlib import Path
from typing import Any

from ..family import quality_reviewers as family_quality_reviewers, role_intake; from . import directory_domain as resident_directory_domain, execution_domain as resident_execution_domain, fork_domain as resident_fork_domain, intake_domain as resident_intake_domain, lifecycle_domain as resident_lifecycle_domain, lifecycle_steps_domain as resident_lifecycle_steps_domain, lineage as resident_lineage, management_domain as resident_management_domain, media_domain as resident_media_domain, record_domain as resident_record_domain, registration_domain as resident_registration_domain, restart_domain as resident_restart_domain, workspace_domain as resident_workspace_domain


from . import protocol as resident_protocol


class ResidentDomainHost:
    """Application adapter for capabilities owned by the Resident domain."""

    @staticmethod
    def enqueue_workspace_cleanup(connection, resident_id):
        resident_record_domain.lifecycle_operations().enqueue_cleanup(
            resident_id, [{"kind": "workspace_document", "resident_id": resident_id}], connection=connection
        )

    @staticmethod
    def record_accepted_input(connection, resident_id, message_id):
        from .conversation_stream import get_repository
        return get_repository().record_accepted_input(connection, resident_id, message_id)

    @staticmethod
    def record_execution_inputs(resident_id, execution, *, connection):
        from .execution_links import record_execution_inputs
        return record_execution_inputs(resident_id, execution, connection=connection)

    @staticmethod
    def ensure_family_reviewers(resident_id, actor, *, kind, reviewer_id=""):
        return family_quality_reviewers.ensure(resident_id, actor, kind=kind, reviewer_id=reviewer_id)

    @staticmethod
    def family_reviewer_instructions(record):
        return family_quality_reviewers.instructions(record)

    @staticmethod
    def reviewer_identity(content):
        return family_quality_reviewers.reviewer_identity(content)

    @staticmethod
    def migrate_quota_closed_account(catalog, record, settings, account, accounts):
        return resident_quota_intake._migrate_closed(catalog, record, settings, account, accounts)

    @staticmethod
    def settle_native_questions(connection, resident_id, *, input_id, cancelled):
        from ..user_pending_questions import settle_native
        settle_native(connection, resident_id, input_id=input_id, cancelled=cancelled)

    @staticmethod
    def prepare_pending_questions(resident_id, message, repository):
        from .. import user_pending_questions
        return user_pending_questions.prepare(resident_id, message, repository)

    @staticmethod
    def is_personal_mobile_message(facade, message):
        from .. import personal_phone_assistant
        return personal_phone_assistant.is_mobile(facade, message)

    @staticmethod
    def personal_mobile_member(facade):
        from .. import personal_phone_assistant
        return personal_phone_assistant.existing_member(facade)

    @staticmethod
    def ensure_personal_mobile_member(facade, actor):
        from .. import personal_phone_assistant
        return personal_phone_assistant.ensure(facade, actor)

    @staticmethod
    def relay_family_message(*args, **kwargs):
        from ..relay_domain import relay_message
        return relay_message(*args, **kwargs)

    _delegates = {
        name: module
        for module, names in (
            (execution_work, ("public_queue", "is_active", "submitted_execution_id", "completion_applied", "conversation_state")),
            (input_recovery, ("requeue",)),
            (resident_quota_intake, ("recheck_quota_closed_intake",)),
            (mailbox, ("project_messages",)),
            (resident_protocol, ("deliver_resident_input", "cancel_resident_input", "_stored_resident_input_state")),
            (role_intake, (
                "reserve_candidate",
                "auto_migration_enabled", "auto_migration_priority",
                "quota_switch_state", "quota_switch_policy", "definitive_migration_failure",
            )),
            (resident_directory_domain, (
                "get_resident_user_message_count", "get_resident_user_message_counts",
                "get_resident_context_pressures", "get_lineage_node_metadata",
            )),
            (resident_execution_domain, ("resume_resident_execution",)),
            (resident_fork_domain, (
                "create_resident_full_context_fork", "create_resident_compacted_context_fork",
                "create_resident_fork_from_message",
                "create_resident_context_fork",
            )),
            (resident_management_domain, (
                "rename_resident_identity", "rename_resident_title", "update_resident",
                "move_resident_identities", "transition_resident_state", "apply_deferred_context_clear",
            )),
            (resident_intake_domain, ("deliver_resident_message_content", "preflight_resident_input", "existing_resident_delivery")),
            (resident_lifecycle_domain, (
                "observe_committed_resident_transfer",
                "terminate_resident_work",
                "directory_move_execution_scope",
                "terminate_lineage_scripts",
            )),
            (resident_lifecycle_steps_domain, ("apply_resident_lifecycle_step", "resume_resident_lifecycle_operation")),
            (resident_media_domain, ("cleanup_expired_input_images",)),
            (resident_record_domain, ("sync_lineage_member_credentials",)),
            (resident_registration_domain, (
                "register_resident", "confirm_resident_registration",
            )),
            (resident_restart_domain, (
                "restart_resident_session", "get_resident_session_restart",
                "cancel_resident_session_restart",
            )),
            (resident_workspace_domain, (
                "delete_resident_identities",
                "get_resident_workspace_roots",
                "add_resident_reference_workspace", "remove_resident_reference_workspace",
                "resolve_resident_identity",
            )),
        )
        for name in names
    }

    def __getattr__(self, name: str) -> Any:
        module = self._delegates.get(name)
        if module is None:
            raise AttributeError(name)
        return getattr(module, name)

    @staticmethod
    def invalidate_lineage_access_projection(lineage_id: str) -> None:
        resident_lineage.invalidate_access_projection(lineage_id)

    @staticmethod
    def prepare_registered_lineage_deletion(
        lineage_id: str,
        preferred_resident_id: str,
        actor: str,
    ):
        records = [
            item
            for item in resident_lineage.for_lineage(lineage_id)
            if isinstance(item, dict)
            and str(item.get("lineage_id") or "") == lineage_id
        ]
        if not records:
            return None
        target = next(
            (
                item
                for item in records
                if preferred_resident_id
                and str(item.get("resident_id") or "")
                == preferred_resident_id
                and resident_lineage.is_lineage_leader(item)
            ),
            None,
        )
        if target is None:
            target = next(
                (
                    item
                    for item in records
                    if resident_lineage.is_lineage_leader(item)
                ),
                None,
            )
        if target is None:
            # A formal Lineage may have members without a designated leader.
            # This record locates the aggregate; it does not acquire a role.
            target = min(records, key=lambda item: str(item.get("resident_id") or ""))
        return resident_workspace_domain.prepare_resident_lineage_deletion(
            str(target.get("resident_id") or ""),
            actor,
        )

    @staticmethod
    def authorize_workspace_path(
        path: Path,
        actor: str,
        *,
        write: bool = False,
    ) -> dict[str, Any]:
        """Whether an absolute path may be read (or written): the object holding it decides (decision_b820faf42218 §5.5).

        The path belongs to the deepest live Workspace or personal AMA folder
        holding it, else to the shared collaboration folder it is in. A file
        outside those folders is read-only under the scheme's R default.
        """
        from ..lineage.access_policy import file_reaches, path_resource
        from ..workspace_domain import SHARED_COLLABORATION_ROOTS

        found = path_resource(str(path), shared_roots=SHARED_COLLABORATION_ROOTS)
        if found is None:
            # Use the resolved absolute name as an unplaced R element, as
            # host directory browsing does. It is never a Workspace address.
            if write or not path.is_absolute() or not file_reaches(actor, str(path), write=False):
                raise PermissionError("actor cannot read linked file")
            return {"root": path.parent, "can_write": False, "source": "unregistered"}
        root, resource_id, owner = found
        if not file_reaches(actor, resource_id, write=write, owner=owner):
            raise PermissionError("actor has no accessible Workspace for link path")
        can_write = write or file_reaches(actor, resource_id, write=True, owner=owner)
        return {"root": Path(root), "can_write": can_write, "source": "shared" if resource_id == root else "workspace"}
