"""Resident domain responsibilities: registration."""
from __future__ import annotations

from management_common.principal.principal_core import is_user_or_resident

from ...identity import resource_ids as identity_contract; from .. import invariant_locks, resource_client, workspace_dependencies; from . import backend as resident_backend, catalog as resident_catalog, execution_provider as resident_execution_provider, lineage as resident_lineage, store as resident_store, record_domain as resident_record_domain, runtime_domain as resident_runtime_domain, session_backend_domain as resident_session_backend_domain, workspace_domain as resident_workspace_domain
from ..domain_ports import resident_lineage_host_port
from .access import can_manage_resident as _can_manage_resident, manage_refusal
from . import domain_common as resident_domain_common, fork_domain as resident_fork_domain
from .. import project_folders
from management_common.actor_identity import canonical_actor_id, same_actor as _same_actor
from management_portal.execution.accounts.accounts import resolve_account_configuration
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from pathlib import Path
from typing import Any
import copy
from contextlib import contextmanager


def _confirm_registered_resident_resources(
    record: dict[str, Any], *, committed_revision: int | None = None,
) -> None:
    from management_common.projection_receipts import project_committed
    from .resource_projection import ResidentResourcePublisher

    store = resident_catalog.get_catalog().state_store
    project_committed(
        resident_record_domain.resident_registration_projection_receipt(record, committed_revision=committed_revision),
        lambda: ResidentResourcePublisher(store, resource_client).confirm(record["resident_id"]),
    )


def confirm_resident_registration(resident_id: str, actor: str) -> dict[str, Any]:
    """Retry publication of an existing identity without registering or launching it."""
    record = resident_catalog.get_catalog().get(resident_id)
    if record.get("deleted_at"):
        raise KeyError(resident_id)
    if not _can_manage_resident(record, actor):
        raise manage_refusal(record)
    resident_catalog.get_catalog().state_store.ensure_resident_registration_projection(resident_id)
    _confirm_registered_resident_resources(record)
    return resident_catalog.get_catalog().get(resident_id)


def register_resident(
    payload: dict, actor: str, *, lineage_node: dict[str, Any] | None = None,
    creation_key: str = "", operation_id: str = "",
) -> dict:
    record, _lineage = register_resident_and_lineage(payload, actor, lineage_node=lineage_node,
                                        creation_key=creation_key, operation_id=operation_id)
    return record


def register_resident_and_lineage(
    payload: dict, actor: str, *,
    lineage_node: dict[str, Any] | None = None,
    project_principal: bool = False,
    personal_owner: str = "",
    creation_key: str = "",
    operation_id: str = "",
) -> tuple[dict, dict | None]:
    from ..creation_intents import CreationIntent
    from ..lineage import aggregate as lineage_aggregate
    actor_id = canonical_actor_id(actor)
    intent = CreationIntent('resident', actor_id, {
        'payload': payload, 'lineage_node': lineage_node,
        'project_principal': project_principal, 'personal_owner': personal_owner,
    }, operation_id or (f"{payload.get('lineage_id', '')}:{creation_key}" if creation_key else ''))
    with intent.open(lambda: _registration_ids(payload)):
        if intent.snapshot.get('completed'):
            record = confirm_resident_registration(intent.snapshot['record']['resident_id'], actor_id)
            _prepare_registered_context(record, actor_id)
            record = resident_catalog.get_catalog().get(record["resident_id"])
            return record, lineage_aggregate.read_lineage(record['lineage_id'], actor=actor_id)
        return _register_resident_and_lineage(payload, actor_id, lineage_node=lineage_node,
            project_principal=project_principal, personal_owner=personal_owner,
            creation_key=creation_key, intent=intent)


def _register_resident_and_lineage(
    payload, actor, *, lineage_node, project_principal, personal_owner, creation_key, intent,
):
    """Prepare an unpublished identity outside state locks, then commit its graph membership.

    ``personal_owner`` registers that User's own Ask Me Anything: a new
    personal Lineage outside any Project, created by the User alone.
    """
    actor_id = canonical_actor_id(actor)
    record, payload, workspace_path, runtime_settings = _prepare_registration_record(
        payload, actor_id, lineage_node, project_principal, personal_owner, intent,
    )
    try:
        with _stage_registration(record, payload, workspace_path, runtime_settings, actor_id, intent) as stage:
            creation, operations, preparation_id = stage
            registered_lineage = _commit_registration(
                record, actor_id, operations, preparation_id,
                joins_canonical_lineage=not bool(str(payload.get("lineage_folder_path") or "").strip()),
                lineage_node=lineage_node, personal_owner=personal_owner, creation_key=creation_key,
                creation=creation, intent=intent,
            )
    except Exception as error:
        _cleanup_failed_registration(intent, actor_id, error)
        raise
    # Resource acknowledgement is outside state locks. A failed publication
    # retains the committed identity and outbox for exact-identity recovery.
    _confirm_registered_resident_resources(
        record, committed_revision=int(registered_lineage["revision"]),
    )
    _prepare_registered_context(record, actor_id)
    with resident_record_domain.state_lock(record["resident_id"]):
        current = resident_lineage.find(record["resident_id"])
        if current is None:
            raise KeyError("Resident deleted after registration")
    return current, registered_lineage



def _prepare_registered_context(record, actor):
    # Registration never runs a model turn. Explicit compacted inheritance
    # prepares the existing initialization work owner, including replay after
    # publication acknowledgement was lost; the worker performs the work.
    from .fork_context import requires_initial_context_compaction
    if requires_initial_context_compaction(record):
        from .initialization import _prepare_retry
        _prepare_retry(record["resident_id"], actor)


def _registration_ids(payload):
    return {"resident_id": unique_resident_id(),
            "lineage_id": str(payload.get("lineage_id") or "").strip() or resident_domain_common.new_lineage_id()}


def _prepare_registration_record(payload, actor_id, lineage_node, project_principal, personal_owner, intent):
    if "source_context_mode" in payload:
        raise ValueError("使用 fork_mode 与 recent_rounds，不再接受 source_context_mode")
    title = str(payload.get("title") or "").strip()
    if not title:
        raise ValueError("title 为必填")
    project_id = str(payload.get("project_id") or "").strip()
    personal_member_owner = _check_registration_authority(
        payload, actor_id, project_id,
        lineage_node=lineage_node, project_principal=project_principal, personal_owner=personal_owner,
    )
    from .reporting_policy import normalize as normalize_reporting
    reporting = normalize_reporting(payload["reporting"]) if "reporting" in payload else None
    unconfigured = not payload.get("backend")
    # Enrollment provisions an identity and mailbox before a user chooses an account.
    backend = str(payload.get("backend") or "codex").strip() or "codex"
    mode = str(payload.get("mode") or "new_session").strip().lower()
    if not intent.snapshot.get("record") and not intent.snapshot.get("resident_id"):
        # A pre-cutover rejection could have committed the request before allocating IDs.
        intent.snapshot.update(_registration_ids(payload))
        intent.save()
    resident_execution_provider.validate_registration(backend, mode)
    backend_route_id = "" if unconfigured else _registration_route(payload, backend)
    _refuse_supplied_session_ids(payload)
    if intent.snapshot.get('record'):
        record = copy.deepcopy(intent.snapshot['record'])
        runtime_settings = intent.snapshot['runtime_settings']
        workspace_path = Path(record['workspace_path'])
    else:
        record, workspace_path = _new_resident_record(
            payload, actor_id, resident_id=intent.snapshot["resident_id"], lineage_id=intent.snapshot["lineage_id"],
            title=title, project_id=project_id, backend=backend, backend_route_id=backend_route_id,
            project_principal=project_principal, owner=personal_owner or personal_member_owner,
        )
        if unconfigured:
            from management_portal.execution.resident.runtime_settings import normalize_settings
            runtime_settings = normalize_settings(payload.get("runtime_settings") or {}, backend=backend)
        else:
            runtime_settings = resident_runtime_domain.resident_runtime_settings_from_register_payload(
                record, payload, actor_id, record["created_at"],
            )
        if reporting is not None:
            record["reporting"] = reporting
        intent.snapshot.update(record=record, runtime_settings=runtime_settings)
        intent.save()
    return record, payload, workspace_path, runtime_settings


def _cleanup_failed_registration(intent, actor, error):
    from management_common.operation.errors import OperationError, failure_payload
    from .creation_recovery import cancel_failed_registration, terminal_failure

    failure = failure_payload(error)
    if not terminal_failure(failure):
        return
    try:
        cleanup = cancel_failed_registration(intent, actor, failure)
    except Exception as cleanup_error:
        # The saved compensation outbox can resolve a durable failure later.
        cleanup = {
            'resource_id': intent.snapshot['record']['resident_id'], 'cleanup_complete': False,
            'errors': [str(cleanup_error)],
        }
    if isinstance(error, OperationError):
        error.details['creation_cleanup'] = {**cleanup, 'operation_id': intent.key,
                                             'registration_rejected': True}
    else:
        error.add_note('Creation cleanup: ' + str(cleanup))


@contextmanager
def prepare_lineage_registration(payload, actor, *, operation_id):
    """Stage a new member whose node will be stored by its caller's graph commit."""
    from ..creation_intents import CreationIntent

    actor = canonical_actor_id(actor)
    intent = CreationIntent('resident', actor, {'payload': payload, 'graph_registration': True}, operation_id)
    with intent.open(lambda: _registration_ids(payload)):
        record, payload, workspace_path, runtime_settings = _prepare_registration_record(
            payload, actor, {}, False, '', intent,
        )
        try:
            with _stage_registration(record, payload, workspace_path, runtime_settings, actor, intent) as stage:
                creation, operations, preparation_id = stage

                def publish(connection):
                    if not connection.in_transaction:
                        raise RuntimeError("Graph member registration requires a write transaction")
                    _commit_registration(
                        record, actor, operations, preparation_id,
                        joins_canonical_lineage=False, lineage_node=None, personal_owner='', creation_key='',
                        creation=creation, intent=intent,
                    )

                yield record, publish
        except Exception as error:
            # complete() may have changed the in-memory snapshot in a rolled-back outer transaction.
            intent.refresh()
            if not intent.snapshot.get('completed'):
                _cleanup_failed_registration(intent, actor, error)
            raise
    _confirm_registered_resident_resources(record)


def _check_registration_authority(
    payload: dict[str, Any],
    actor_id: str,
    project_id: str,
    *,
    lineage_node: dict[str, Any] | None,
    project_principal: bool,
    personal_owner: str,
) -> str:
    """Check that the actor may register the Resident where it asks.

    Returns the owner of the personal Lineage the Resident joins; empty for any other Lineage.
    """

    personal_member_owner = ""
    if lineage_node is not None:
        home = resident_lineage_host_port.lineage_access_projection(str(payload.get("lineage_id") or ""))
        if home.get("lineage_membership") == "personal":
            from ..lineage.access_policy import actor_can_manage_lineage
            if not actor_can_manage_lineage(home, actor_id):
                raise PermissionError("个人 Lineage 访问被拒绝")
            personal_member_owner = str(home.get("created_by") or "")
    if not project_id and not personal_owner and not personal_member_owner:
        raise ValueError("Resident Lineage 必须选择 Project")
    if personal_owner:
        if (project_id or project_principal
                or lineage_node is not None or str(payload.get("lineage_folder_path") or "").strip()):
            raise ValueError("个人 Lineage 不属于 Project，只能新建")
        if not _same_actor(actor_id, personal_owner):
            raise PermissionError("个人 Lineage 只能由用户本人创建")
    elif project_principal:
        if not is_user_or_resident(actor_id):
            raise PermissionError("Project principal creation requires Project management permission")
    elif identity_contract.is_valid_id(actor_id, "resident"):
        target_lineage_id = str(payload.get("lineage_id") or "").strip()
        resident_lineage_host_port.authorize_lineage_resident_access(target_lineage_id, actor_id)
        if not is_user_or_resident(actor_id):
            raise PermissionError("Target Lineage management permission is required")
        lineage_identity = resident_lineage_host_port.lineage_access_projection(
            target_lineage_id
        )
        if project_id != str(
            lineage_identity.get("project_id") or ""
        ):
            raise PermissionError("Resident 只能在所属 Lineage 的当前 Project 内创建成员")
    return personal_member_owner


def _registration_route(payload: dict[str, Any], backend: str) -> str:
    requested_backend_route_id = str(
        payload.get("backend_route_id") or ""
    ).strip()
    definition = AGENT_PROVIDERS.get(backend)
    backend_route_id = ""
    if backend == "provider_api":
        from management_portal.execution.resident.configuration import validate_api_settings
        validate_api_settings(requested_backend_route_id, {}, {})
        backend_route_id = requested_backend_route_id
    if definition:
        account = resolve_account_configuration(definition.provider, requested_backend_route_id)
        backend_route_id = str(account.get("backend_route_id") or "")
    return backend_route_id


def _refuse_supplied_session_ids(payload: dict[str, Any]) -> None:
    supplied_session_fields = sorted(
        {
            str(key)
            for key in payload
            if str(key) in resident_backend.PERSISTED_SESSION_FIELDS
            or str(key).lower() == "session_id"
            or str(key).lower().endswith("_session_id")
            or str(key).lower().endswith("_thread_id")
        }
    )
    if supplied_session_fields:
        raise ValueError(
            "Resident registration does not accept backend Session IDs: "
            + ", ".join(supplied_session_fields)
        )


def _new_resident_record(
    payload: dict[str, Any],
    actor_id: str,
    *,
    resident_id: str,
    lineage_id: str,
    title: str,
    project_id: str,
    backend: str,
    backend_route_id: str,
    project_principal: bool,
    owner: str,
) -> tuple[dict[str, Any], Path]:
    """The unpublished identity of the new Resident, and its Lineage Folder."""

    from .projection import _optional_absolute_paths
    workspace_paths = _optional_absolute_paths(payload.get("workspace_paths"))
    if lineage_id and not identity_contract.is_valid_id(lineage_id, "lineage"):
        raise ValueError("lineage_id must be a canonical lineage_* ID")
    source_resident_id = str(payload.get("source_resident_id") or "").strip()
    if source_resident_id:
        identity_contract.validate_id(source_resident_id, "resident")
    lineage_folder_raw = str(payload.get("lineage_folder_path") or "").strip()
    if lineage_folder_raw:
        workspace_path = safe_absolute_path(lineage_folder_raw)
    else:
        # A new Lineage's folder follows the Project it is created in.
        workspace_path = resident_lineage_host_port.lineage_folder_for_project(
            lineage_id, str(payload.get("lineage_project_id") or project_id).strip(),
        ).resolve(strict=False)
    workspace_root = workspace_path.parent
    requested_workspace_bindings = [
        copy.deepcopy(item)
        for item in payload.get("workspace_bindings") or []
        if isinstance(item, dict) and str(item.get("path") or "").strip()
    ]
    now = resident_domain_common.now_iso()
    record = {
        "resident_id": resident_id,
        "folder_schema": resident_domain_common.LINEAGE_FOLDER_SCHEMA_VERSION,
        "lineage_id": lineage_id,
        "lineage_title": str(payload.get("lineage_title") or title),
        "lineage_project_id": str(payload.get("lineage_project_id") or project_id),
        "title": title,
        "project_id": project_id,
        "backend": backend,
        "backend_route_id": backend_route_id,
        "workspace_root": str(workspace_root),
        "workspace_path": str(workspace_path),
        "workspace_paths": workspace_paths,
        "workspace_bindings": requested_workspace_bindings,
        "session_state": "pending_create",
        "registration_state": "initializing",
        "created_at": now,
        "updated_at": now,
        "created_by": actor_id,
    }
    if project_principal:
        record["principal_hierarchy"] = {"level": "project", "category": "project_leader", "scope_ids": [project_id]}
    if owner:
        record["principal_hierarchy"] = {"level": "user", "category": "personal_ama", "scope_ids": [owner]}
        record["personal_owner_id"] = owner
    if source_resident_id:
        record["source_resident_id"] = source_resident_id
    resident_record_domain.apply_resident_resource_identity(record)
    resident_record_domain.set_resident_owned_workspace_binding(record)
    resident_workspace_domain.set_resident_reference_bindings(record, [*workspace_paths, *[item["path"] for item in requested_workspace_bindings]])
    return record, workspace_path


def require_synchronous_resident_creation(request, snapshot):
    """Contract for legacy normal-unwind cancellation of plain allocations.

    _stage_registration's initializer calls ensure_resident_workspace with a
    private folder: only synchronous mkdir/open/write. Runtime settings stage in
    memory before commit. No source initialization or pending fork is admissible.
    Keep this contract aligned with that path if registration gains new effects.
    """
    payload = request.get('payload', {})
    record = snapshot.get('record', {})
    if (set(payload) != {'title', 'lineage_id', 'project_id', 'lineage_title', 'lineage_folder_path'}
            or not payload.get('lineage_folder_path') or not payload.get('lineage_id')
            or set(request) != {'payload', 'lineage_node', 'project_principal', 'personal_owner'}
            or request.get('project_principal') or request.get('personal_owner')
            or not isinstance(request.get('lineage_node'), dict)
            or set(snapshot) - {'record', 'runtime_settings', 'normal_handler_completion', 'cancellation'}
            or any(k in record for k in ('_pending_agent_data_fork', 'source_resident_id', 'fork_mode'))
            or record.get('session_state') != 'pending_create'
            or record.get('registration_state') != 'initializing'):
        raise ValueError('Creation is outside the synchronous Resident initializer contract')
    _refuse_supplied_session_ids(record)


@contextmanager
def _stage_registration(record, payload, workspace_path, runtime_settings, actor_id, intent):
    """Prepare recoverable folder, settings and Provider effects before locking the Lineage."""
    resident_id = record["resident_id"]
    resident_folder = resident_record_domain.resident_folder_path(record)
    folder_supplied = bool(str(payload.get("lineage_folder_path") or "").strip())
    target = resident_folder if folder_supplied else workspace_path
    creation = workspace_dependencies.resident_creation(
        resident_id, actor=actor_id, intent=intent, bindings=record["workspace_bindings"],
    )
    operations = resident_record_domain.lifecycle_operations()
    with creation.prepare([(target, 'directory')]), operations.prepare(resident_id, lambda operation_id: [{
        "kind": "registration_abort", "record": dict(record), "actor": actor_id,
        "creation_operation_id": intent.key,
        "creation_request_id": intent.source_operation_id,
        "creation_instruction_id": intent.instruction_id,
        # Creation alone owns directory evidence. Provider compensation must
        # never rename or delete an unproven target (including a replacement).
        "source": "",
    }], operation_id=intent.key) as preparation_id:
        operations.record_creation_attempt(preparation_id, request_id=intent.source_operation_id,
                                           instruction_id=intent.instruction_id)
        def initialize(_index, stage):
            from management_common.filesystem_paths import filesystem_path
            stage = filesystem_path(stage)
            folder = stage if folder_supplied else stage / 'residents' / resident_id
            if not folder_supplied:
                from ..lineage.state import initialize_lineage_folder

                initialize_lineage_folder(stage, {
                    "lineage_id": record["lineage_id"],
                    "title": str(record.get("lineage_title") or record["title"]).strip()[:140] or "未命名 Lineage",
                })
            resident_workspace_domain.ensure_resident_workspace(record, folder=folder)
            if payload.get("initial_instructions"):
                # Only the newly staged creation folder is written. Replays do
                # not replace an existing Resident's user-owned instructions.
                from management_common.filesystem_paths import filesystem_path
                filesystem_path(folder / resident_domain_common.RESIDENT_INSTRUCTIONS_FILE).write_text(
                    str(payload["initial_instructions"]), encoding="utf-8")
        creation.publish(initialize)
        resident_runtime_domain.write_resident_runtime_settings(record, runtime_settings)
        if bool(payload.get("initialize_from_source")) and not intent.snapshot.get('context_prepared'):
            source_resident_id = str(payload.get("source_resident_id") or "").strip()
            if not source_resident_id:
                raise ValueError(
                    "initialize_from_source requires source_resident_id"
                )
            resident_fork_domain.initialize_resident_context_from_source(
                record,
                source_resident_id,
                str(payload.get("fork_mode") or "full"),
                actor_id,
                preparation_id=preparation_id,
                recent_rounds=payload.get("recent_rounds"),
                message=payload.get("message"),
            )
            intent.snapshot.update(record=copy.deepcopy(record), context_prepared=True)
            intent.save()
        resident_session_backend_domain.materialize_pending_agent_data_fork(record, actor_id)
        yield creation, operations, preparation_id


def _commit_registration(
    record: dict[str, Any],
    actor_id: str,
    operations: Any,
    preparation_id: str,
    *,
    joins_canonical_lineage: bool,
    lineage_node: dict[str, Any] | None,
    personal_owner: str,
    creation_key: str,
    creation,
    intent,
) -> dict[str, Any] | None:
    """Publish identity and Lineage membership in one domain commit.

    Only this publication is serialized. No workspace preparation, native
    Fork or Provider wait holds its scope.
    """

    from .projection import _resident_lineage_node_projection
    from ..creation_intents import directory_creation_scope
    resident_id, lineage_id = record["resident_id"], record["lineage_id"]
    registered_lineage = None

    def commit_registration() -> None:
        nonlocal registered_lineage
        if joins_canonical_lineage:
            projection = _resident_lineage_node_projection(record)
            if personal_owner:
                projection["lineage_membership"] = "personal"
            registered_lineage = resident_lineage_host_port.initialize_resident_lineage(
                projection, actor_id,
            )
        record["registration_state"] = "resource_pending"
        if lineage_node is not None:
            registered_lineage = resident_lineage_host_port.add_registered_resident_node(
                _resident_lineage_node_projection(record), actor_id,
                node_options=lineage_node,
            )
            if registered_lineage is None:
                raise ValueError("Target Lineage is no longer available")
        from management_portal.resources.workspace.store import get_workspace_store
        from management_portal.resources.workspace_seed import register_owned_workspace
        from .workspace_storage import apply_binding_projection
        workspace_dependencies.validate_creation_bindings(
            creation, record["workspace_bindings"], connection=connection,
            legacy=creation.workspace_dependencies is None,
        )
        workspaces = get_workspace_store()
        workspaces.cleanup.lock(connection)
        team_workspace = Path(record["workspace_path"]) / "workspace"
        if joins_canonical_lineage:
            register_owned_workspace(lineage_id, team_workspace, creation, connection)
        defaults = [(lineage_id, team_workspace)]
        if registered_lineage and registered_lineage.get("leader_resident_id") == resident_id and record.get("project_id"):
            project_id = record["project_id"]
            defaults.append((project_id, project_folders.project_root_for_id(project_id) / "workspace"))
        late_dependencies = set()
        for owner_id, path in defaults:
            binding = workspaces.owned_binding(owner_id, path, connection=connection)
            if binding is None:
                continue
            # The exact owner and path are fixed by the registration. These
            # late defaults cannot adopt a self-owned Workspace.
            workspace_id = binding["workspace_id"]
            if workspace_id == owner_id:
                raise ValueError("A default Workspace must be owned by its Lineage or Project")
            late_dependencies.add(workspace_id)
            if all(item["workspace_id"] != workspace_id for item in record["workspace_bindings"]):
                record["workspace_bindings"].append(binding)
        workspace_dependencies.require_active_workspaces(late_dependencies, connection=connection)
        apply_binding_projection(record)
        resident_record_domain.save_resident_record(record)
        if lineage_node and lineage_node.get("family_id"):
            from ..domain_ports import family_template_port
            family_template_port.join_new_resident(lineage_id, resident_id, actor_id, lineage_node["family_id"], initial_completion={})
            from ..lineage import aggregate as lineage_aggregate
            registered_lineage = lineage_aggregate.read_lineage(lineage_id, actor=actor_id)
        if creation_key:
            # Identity, graph membership, publication outbox and request
            # association must become visible in the same domain commit.
            with resident_catalog.get_catalog().state_store.resident_creation_operations.transaction(lineage_id, creation_key) as receipt:
                receipt["resident_id"] = resident_id
        operations.commit_preparation(preparation_id)

    with invariant_locks.lineage_scope(lineage_id, operation="resident.register.commit"):
        # Serialize only this identity; unrelated registrations remain independent.
        with invariant_locks.catalog_lock(f"resident-registration:{resident_id}", operation="resident.register.commit"):
            store = resident_catalog.get_catalog().state_store
            with store.database.transaction() as connection, directory_creation_scope(creation.key), \
                    creation.identity_registration(connection):
                # Membership writers acquire the Lineage row before reserving
                # directory paths. Normalization can register paths too, so
                # acquire this row before entering any of the publication work.
                store.lock_lineage_definition(lineage_id)
                commit_registration()
                with creation.registration(connection):
                    intent.complete(connection)
                    if creation.scope_id:
                        from management_common.resource.lifecycle import current_lifecycle
                        identities = [record['owned_workspace_id']]
                        if joins_canonical_lineage:
                            identities.append(lineage_id)
                        for identity in identities:
                            connection.execute(f'INSERT INTO "{creation.lifecycle.db.schema}".allocations(resource_id,scope_id) '
                                               'VALUES (%s,%s) ON CONFLICT DO NOTHING', (identity, current_lifecycle()))
    return registered_lineage


def unique_resident_id() -> str:
    catalog = resident_catalog.get_catalog()
    while True:
        candidate = resident_domain_common.new_resident_id()
        if not catalog.get_many([candidate]):
            return candidate


def safe_absolute_path(raw: str) -> Path:
    if not raw.strip():
        raise ValueError("workspace_root 不能为空")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError("workspace_root 必须是绝对路径")
    resolved = path.resolve(strict=False)
    # Lineage folders live only in the lineages and projects areas.
    allowed = [
        resident_domain_common.AGENTS_ROOT.resolve(strict=False),
        resident_domain_common.PROJECTS_ROOT.resolve(strict=False),
    ]
    if not any(resolved == root or root in resolved.parents for root in allowed):
        raise ValueError("Lineage 目录只能位于当前实例的 lineages 或 projects 区域：" + "、".join(map(str, allowed)))
    return resolved
