from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from management_common.resource.identity import get_resource_type_registry
from management_common.service_rpc import ExchangeError, exchange, json_value
from management_common.operation.errors import OperationError
from management_common.service.socket import SERVICE_RESTART_WAIT_SECONDS

from .address import AddressParser, ResourceAddress
from .config import resource_rpc_signing_key_file, resource_service_socket
from .errors import ResourceServiceUnavailable, resource_error_from_payload
from .portal import portal_url_for_address
from .rpc_auth import SOCIETY_FACT_METHODS, DOMAIN_PROJECTION_METHODS, RPC_ACTOR_METHODS, WEB_PROJECTION_METHODS, load_rpc_signing_key, sign_rpc_auth


class ResourceServiceClient:
    """Thin ResourceService RPC client; ID parsing remains a pure local contract."""

    _RPC_GRACE_SECONDS = 15.0
    _INDEX_READY_SECONDS = 90.0
    # Transport budget for the command RPC. The device owner independently
    # enforces its execution limit; clients need not load optional applications
    # or inspect device state to wait for the signed server response.
    _DEVICE_COMMAND_WAIT_SECONDS = 120.0

    def __init__(
        self,
        socket_path: Path | str | None = None,
        *,
        timeout: float = 30.0,
    ) -> None:
        self.socket_path = Path(socket_path or resource_service_socket())
        self.timeout = max(0.1, float(timeout))
        self._identity = get_resource_type_registry()
        self._addresses = AddressParser(self._identity)
        self._rpc_signing_key_path = resource_rpc_signing_key_file(
            socket_path=self.socket_path
        )
        self._rpc_signing_key = load_rpc_signing_key(
            required=False,
            path=self._rpc_signing_key_path,
        )

    def _index_read_timeout(self) -> float:
        return max(
            self.timeout,
            self._INDEX_READY_SECONDS + self._RPC_GRACE_SECONDS,
        )

    def _wait_timeout(
        self,
        params: Mapping[str, Any],
        *,
        wait_key: str,
        timeout_key: str,
        default: float,
    ) -> float | None:
        if not bool(params.get(wait_key)):
            return None
        try:
            requested = float(params.get(timeout_key) or default)
        except (TypeError, ValueError):
            requested = default
        return max(self.timeout, requested + self._RPC_GRACE_SECONDS)


    def personal_entry_candidates(self, resident_ids):
        return self._exchange("resource.personal_entry_candidates", {
            "resident_ids": list(resident_ids), "actor": "portal",
        })

    def disk_workspace_paths(self):
        return self._exchange("resource.disk_workspace_paths", {"actor": "portal"})

    def delete_knowledge_detail(self, kb_id, *, actor):
        return self._exchange("resource.delete_knowledge_detail", {"kb_id": kb_id, "actor": actor})

    def knowledge_graph(self, *, kb_id="", refresh=False, actor):
        return self._exchange("resource.knowledge_graph", {"kb_id": kb_id, "refresh": refresh, "actor": actor},
                              timeout=self._index_read_timeout())

    def article_knowledge_item(self, kb_id, *, actor):
        return self._exchange("resource.article_knowledge_item", {"kb_id": kb_id, "actor": actor})

    def update_detail_file(self, address, *, actor, text=None, body=None, expected_version=None):
        return self._exchange("resource.update_detail_file", {
            "address": address, "text": text, "body": body, "expected_version": expected_version,
            "actor": actor,
        })

    def catalog_search(self, operation: str, arguments: Mapping[str, Any], *, actor: str, replay: bool = False):
        return self._exchange("resource.catalog_search", {
            "operation": operation, "arguments": dict(arguments), "actor": actor, "replay": replay,
        })

    def new_id(self, resource_type: str, existing_ids: Iterable[str] = ()) -> str:
        return self._identity.new_id(resource_type, existing_ids)

    def validate_id(self, resource_id: str, resource_type: str | None = None):
        return self._identity.validate(resource_id, resource_type)

    def is_valid_id(self, resource_id: str, resource_type: str | None = None) -> bool:
        try:
            self.validate_id(resource_id, resource_type)
        except ValueError:
            return False
        return True

    def parse_address(self, address: str | Mapping[str, str]) -> ResourceAddress:
        return self._addresses.parse(address)

    @staticmethod
    def portal_url_for_address(address: object, resource_type: object = "") -> str:
        return portal_url_for_address(address, resource_type)

    def _exchange(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        expect_content: bool | str = False,
        restart_wait: float = SERVICE_RESTART_WAIT_SECONDS,
    ) -> Any:
        method_name = str(method or "")
        clean_params = json_value(params or {})
        from management_common.resource.lifecycle import current_lifecycle

        internal_projection = method_name in DOMAIN_PROJECTION_METHODS or method_name in SOCIETY_FACT_METHODS or method_name in WEB_PROJECTION_METHODS
        if not internal_projection and method_name in RPC_ACTOR_METHODS and clean_params.get("actor") and current_lifecycle():
            clean_params["_resource_lifecycle_id"] = current_lifecycle()
        if method_name in {"resource.update", "resource.update_detail_file"}:
            from management_common.execution.association import current_execution_id

            if current_execution_id():
                clean_params["_execution_id"] = current_execution_id()
        if internal_projection:
            # Internal projections execute as the signing service.
            clean_params.pop("_resource_lifecycle_id", None)
        actor = (
            str(clean_params.pop("actor", "") or "").strip()
            if method_name in RPC_ACTOR_METHODS
            else ""
        )
        def sign(method, params, actor):
            if self._rpc_signing_key is None:
                self._rpc_signing_key = load_rpc_signing_key(
                    required=False, path=self._rpc_signing_key_path,
                )
            if self._rpc_signing_key is not None:
                return sign_rpc_auth(self._rpc_signing_key, method, params, actor=actor)
            if actor:
                params["actor"] = actor
            return None

        def read_content(response, stream):
            content = response.get("content")
            if expect_content == "optional" and content is None:
                return dict(response.get("result") or {})
            if not isinstance(content, dict) or type(content.get("length")) is not int or content["length"] < 0:
                raise ExchangeError("ResourceService returned an invalid content envelope", code="rpc.unknown")
            data = stream.read(content["length"])
            if len(data) != content["length"]:
                raise ExchangeError("ResourceService content stream ended early", code="rpc.unknown")
            return data, str(content.get("content_type") or "application/octet-stream"), dict(content.get("resolved") or {})

        try:
            return exchange("resource", self.socket_path, method_name, clean_params, actor=actor, sign=sign,
                            timeout=self.timeout if timeout is None else max(0.1, float(timeout)),
                            restart_wait=restart_wait, read_result=read_content if expect_content else None)
        except ExchangeError as exc:
            raise ResourceServiceUnavailable(str(exc), retryable=exc.retryable, commit_state=exc.commit_state) from exc
        except OperationError as exc:
            self._raise_remote_error(exc.failure_payload())

    @staticmethod
    def _raise_remote_error(payload: dict[str, Any]) -> None:
        error = resource_error_from_payload(payload)
        if isinstance(error, OperationError):
            error.http_status = payload.get("http_status", error.http_status)
            error.retryable = payload.get("retryable", error.retryable)
            error.commit_state = payload.get("commit_state", error.commit_state)
        raise error

    def register(
        self,
        resource_type: str,
        payload: Mapping[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        result = self._exchange(
            "resource.register",
            {"resource_type": resource_type, "payload": dict(payload), **kwargs},
            timeout=self._wait_timeout(
                kwargs,
                wait_key="wait_for_index",
                timeout_key="index_timeout",
                default=15.0,
            ),
        )
        return dict(result or {})

    def update(
        self,
        resource_id: str,
        payload: Mapping[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        result = self._exchange(
            "resource.update",
            {"resource_id": resource_id, "payload": dict(payload), **kwargs},
            timeout=self._wait_timeout(
                kwargs,
                wait_key="wait_for_index",
                timeout_key="index_timeout",
                default=15.0,
            ),
        )
        return dict(result or {})

    def settle_terminal_changes(self, task_id, lease_owner, attempt):
        return self._exchange("resource.content_changes.settle_terminal", {
            "actor": "society-service", "task_id": task_id,
            "lease_owner": lease_owner, "attempt": attempt,
        })

    def content_changes_committed(self, execution_id, resident_id, message_id, change_ids):
        return self._exchange("resource.content_changes.committed", {
            "actor":"society-service", "execution_id":execution_id,
            "resident_id":resident_id, "message_id":message_id, "change_ids":list(change_ids)})

    def execution_content_changes(self, execution_id: str, *, actor: str) -> list[dict[str, Any]]:
        return self._exchange("resource.execution_content_changes", {"execution_id": execution_id, "actor": actor})

    def unregister(self, resource_id: str, **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.unregister",
            {"resource_id": resource_id, **kwargs},
            timeout=self._wait_timeout(
                kwargs,
                wait_key="wait_for_index",
                timeout_key="index_timeout",
                default=15.0,
            ),
        )
        return dict(result or {})

    def create_knowledge_file(self, resource_id, filename, text, expected_version, *, actor):
        return self._exchange("resource.create_knowledge_file", {
            "resource_id": resource_id, "filename": filename, "text": text,
            "expected_version": expected_version, "actor": actor,
        }, timeout=max(self.timeout, 45 + self._RPC_GRACE_SECONDS))

    def update_knowledge_file_name(self, resource_id, filename, expected_version, *, actor, operation_id=""):
        return self._exchange("resource.update_knowledge_file_name", {
            "resource_id": resource_id, "filename": filename, "expected_version": expected_version,
            "operation_id": operation_id, "actor": actor,
        })

    def cleanup_deleted_resources(self, cause, *, kind, attempt, actor):
        return self._exchange("resource.cleanup_deleted_resources", {
            "cause":cause, "kind":kind, "attempt":attempt, "actor":actor,
        })

    def resume_project_deletion_effects(self, project_id, *, deleted_by, deleted_at, deletion_id=None):
        return self._exchange("resource.resume_project_deletion_effects", {
            "project_id": project_id, "deleted_by": deleted_by, "deleted_at": deleted_at,
            "deletion_id": deletion_id, "actor": "directory-retention",
        })

    def resume_scoped_project_deletion(self, project_id, *, scope_id, actor, deleted_at, deletion_id=None):
        return self._exchange("resource.resume_scoped_project_deletion", {
            "project_id": project_id, "scope_id": scope_id, "actor": actor, "deleted_at": deleted_at,
            "deletion_id": deletion_id,
        })

    def move_knowledge_items(self, project_id, items, *, actor, operation_id=""):
        return self._exchange("resource.move_knowledge_items", {
            "project_id": project_id, "items": items, "operation_id": operation_id, "actor": actor,
        })

    def check_device_ssh(self, resource_id, *, actor, timeout_seconds=15):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 45:
            raise ValueError("SSH timeout_seconds must be an integer from 1 to 45")
        return self._exchange("resource.check_device_ssh", {
            "resource_id": resource_id, "timeout_seconds": timeout_seconds, "actor": actor,
        }, timeout=max(self.timeout, timeout_seconds + self._RPC_GRACE_SECONDS))

    def update_device_ssh_credential(self, resource_id, password, *, actor):
        return self._exchange("resource.update_device_ssh_credential", {
            "resource_id": resource_id, "password": password, "actor": actor,
        })

    def delete_device_ssh_credential(self, resource_id, *, actor):
        return self._exchange("resource.delete_device_ssh_credential", {
            "resource_id": resource_id, "actor": actor,
        })

    def run_device_command(self, resource_id, command, *, actor):
        return self._exchange("resource.run_device_command", {
            "resource_id": resource_id, "command": command, "actor": actor,
        }, timeout=max(self.timeout, self._DEVICE_COMMAND_WAIT_SECONDS + self._RPC_GRACE_SECONDS))

    def update_workbench_page(self, resource_id, job_id, base_revision, html, *, actor,
                              title=None, description=None):
        return self._exchange("resource.update_workbench_page", {
            "resource_id": resource_id, "job_id": job_id, "base_revision": base_revision,
            "html": html, "title": title, "description": description, "actor": actor,
        })

    def update_workbench_reverse_plan(self, resource_id, job_id, plan, *, actor):
        return self._exchange("resource.update_workbench_reverse_plan", {
            "resource_id": resource_id, "job_id": job_id, "plan": plan, "actor": actor,
        })

    def resolve(self, address: str | Mapping[str, str], **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.resolve",
            {"address": address, **kwargs},
            timeout=self._index_read_timeout(),
        )
        return dict(result or {})

    def list_files(self, address, *, actor="", cursor=None, limit=200):
        return self._exchange('resource.list_files', {
            'address': address, 'actor': actor, 'cursor': cursor, 'limit': limit,
        })

    def read_content(
        self,
        address: str | Mapping[str, str],
        *,
        actor: str = "",
        max_bytes: int = 4 * 1024 * 1024,
    ) -> tuple[bytes, str, dict[str, Any]]:
        return self._exchange(
            "resource.read_content",
            {
                "address": address,
                "actor": actor,
                "max_bytes": int(max_bytes),
            },
            timeout=max(self.timeout, 180.0),
            expect_content=True,
        )

    def open_content(
        self,
        address: str | Mapping[str, str],
        *,
        actor: str = "",
        max_bytes: int = 4 * 1024 * 1024,
    ) -> dict[str, Any] | tuple[bytes, str, dict[str, Any]]:
        return self._exchange(
            "resource.open_content",
            {"address": address, "actor": actor, "max_bytes": int(max_bytes)},
            timeout=max(self.timeout, 180.0),
            expect_content="optional",
        )

    def read_content_range(
        self,
        address: str | Mapping[str, str],
        *,
        start: int,
        end: int,
        actor: str = "",
    ) -> tuple[bytes, str, dict[str, Any]]:
        return self._exchange(
            "resource.read_content_range",
            {
                "address": address,
                "actor": actor,
                "start": int(start),
                "end": int(end),
            },
            timeout=max(self.timeout, 180.0),
            expect_content=True,
        )

    def references(self, addresses: list[str], *, actor: str) -> dict[str, Any]:
        return self._exchange("resource.references", {"addresses": addresses, "actor": actor},
                              timeout=self._index_read_timeout())

    def reference(self, address: str | Mapping[str, str], **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.reference",
            {"address": address, **kwargs},
            timeout=self._index_read_timeout(),
        )
        return dict(result or {})

    def query(self, **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.query",
            kwargs,
            timeout=self._index_read_timeout(),
        )
        return dict(result or {})

    def suggest(self, *, actor: str = "", q: str = "", limit: int = 30, resource_type: str = "") -> dict[str, Any]:
        result = self._exchange(
            "resource.suggest",
            {"actor": actor, "q": q, "limit": limit, "resource_type": resource_type},
            timeout=self._index_read_timeout(),
        )
        return dict(result or {})

    def get(self, resource_id: str, *, actor: str = "") -> dict[str, Any]:
        result = self._exchange(
            "resource.get",
            {"resource_id": resource_id, "actor": actor},
            timeout=self._index_read_timeout(),
        )
        return dict(result or {})


    def workspace_rows(self, workspace_ids, *, include_deleted=False):
        return self._exchange("resource.society.workspace_rows", {
            "actor": "society-service", "workspace_ids": list(workspace_ids), "include_deleted": include_deleted,
        })

    def workspace_ancestors(self, path):
        return self._exchange("resource.society.workspace_ancestors", {"actor": "society-service", "path": str(path)})

    def workspace_lifecycle(self, workspace_ids):
        return self._exchange("resource.society.workspace_lifecycle", {"actor": "society-service", "workspace_ids": list(workspace_ids)})

    def registered_projects(self, project_id=None):
        return self._exchange("resource.society.registered_projects", {
            "actor": "society-service", "project_id": project_id,
        })

    def project_deletion_receipt(self, project_id, deleted_by):
        return self._exchange("resource.society.project_deletion_receipt", {
            "actor": "society-service", "project_id": project_id, "deleted_by": deleted_by,
        })

    def creation_workspace_dependencies(self, resource_id, *, creator, operation_id, payload, workspace_ids, scope_id):
        return self._exchange("resource.society.creation_workspace_dependencies", {
            "actor": "society-service", "resource_id": resource_id, "creator": creator,
            "operation_id": operation_id, "payload": payload, "workspace_ids": list(workspace_ids),
            "scope_id": scope_id,
        })

    def resident_creation_status(self, resource_id):
        return self._exchange("resource.society.resident_creation_status", {"actor": "society-service", "resource_id": resource_id})

    def lineage_creator(self, lineage_id):
        return self._exchange("resource.society.lineage_creator", {"actor": "society-service", "lineage_id": lineage_id})

    def sync_collaboration_resource(
        self,
        descriptor: Mapping[str, Any],
    ) -> dict[str, Any]:
        result = self._exchange(
            "resource.collaboration.sync",
            {"descriptor": dict(descriptor), "actor": "society-service"},
            timeout=max(self.timeout, 180.0),
        )
        return dict(result or {})

    def sync_collaboration_resources(
        self,
        resources: Iterable[Mapping[str, Any]],
    ) -> dict[str, Any]:
        result = self._exchange(
            "resource.collaboration.sync-many",
            {"resources": [dict(item) for item in resources], "actor": "society-service"},
            timeout=max(self.timeout, 180.0),
        )
        return dict(result or {})

    def workspace_id_for_path(
        self,
        path: str | Path,
        *,
        preferred_id: str = "",
        registrant: str = "",
    ) -> str:
        from management_common.operation.identity import current_operation_identity
        from management_common.resource.lifecycle import current_lifecycle
        identity = current_operation_identity()
        if current_lifecycle() and identity is None:
            raise PermissionError("Workspace allocation lifecycle requires the operation's authenticated actor")
        actor = identity.principal.id if identity else ""
        # Only the operation's own authenticated actor can be the registrant:
        # the service records the signed actor, never a name. Any other
        # registrant is not recorded and so grants nothing.
        result = self._exchange(
            "resource.collaboration.workspace_id_for_path",
            {"path": str(path), "preferred_id": preferred_id, "actor": actor,
             **({"registrant": True} if registrant and registrant == actor else {})},
        )
        return str(result or "")

    def capabilities(self, resource_type: str) -> dict[str, Any]:
        result = self._exchange(
            "resource.capabilities",
            {"resource_type": resource_type},
        )
        return dict(result or {})

    def refresh(self, **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.refresh",
            kwargs,
            timeout=self._wait_timeout(
                kwargs,
                wait_key="wait",
                timeout_key="timeout",
                default=60.0,
            ),
        )
        return dict(result or {})

    def status(self, *, timeout: float | None = None) -> dict[str, Any]:
        result = self._exchange("resource.status", timeout=timeout, restart_wait=0)
        return dict(result or {})

    def projection_state(self, adapter: str) -> dict[str, Any]:
        result = self._exchange(
            "resource.projection_state",
            {"adapter": adapter},
        )
        return dict(result or {})

    def notify_source_changed(self, **kwargs: Any) -> dict[str, Any]:
        result = self._exchange(
            "resource.notify_source_changed",
            kwargs,
            timeout=max(
                self.timeout,
                float(kwargs.get("timeout") or 0) + self._RPC_GRACE_SECONDS,
            ),
        )
        return dict(result or {})
