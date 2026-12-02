"""Resource-owned facts needed by Society outside a shared domain transaction."""
from management_common.database.time import iso_time
from management_common.instance.locations import located_path, stored_lookup_forms
from pathlib import Path


# This closed set is authenticated as SocietyService, including on a local socket.
SOCIETY_FACT_METHODS = {
    "resource.society.workspace_rows": "workspace_rows",
    "resource.society.workspace_ancestors": "workspace_ancestors",
    "resource.society.workspace_lifecycle": "workspace_lifecycle",
    "resource.society.registered_projects": "registered_projects",
    "resource.society.project_deletion_receipt": "project_deletion_receipt",
    "resource.society.creation_workspace_dependencies": "creation_workspace_dependencies",
    "resource.society.resident_creation_status": "resident_creation_status",
    "resource.society.lineage_creator": "lineage_creator",
}


def _ids(values):
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("workspace_ids must be an array of strings")
    return values


class SocietyFacts:
    def workspace_rows(self, workspace_ids, *, include_deleted=False):
        from .workspace.store import get_workspace_store

        if not isinstance(include_deleted, bool):
            raise ValueError("include_deleted must be boolean")
        return get_workspace_store().rows(_ids(workspace_ids), include_deleted=include_deleted)

    def workspace_ancestors(self, path):
        from .workspace.store import get_workspace_store

        target = Path(path).resolve(strict=False)
        store = get_workspace_store()
        with store.database.read() as connection:
            rows = connection.execute(
                f"SELECT workspace_id, path FROM {store.table} WHERE path=ANY(%s) AND deleted_at IS NULL",
                (stored_lookup_forms([target, *target.parents]),),
            ).fetchall()
        return [{"workspace_id": row["workspace_id"], "path": located_path(row["path"])} for row in rows]

    def workspace_lifecycle(self, workspace_ids):
        from .workspace.store import get_workspace_store

        facts = get_workspace_store().lifecycle_facts(_ids(workspace_ids))
        return {wid: {**row, "deleted_at": iso_time(row["deleted_at"])} for wid, row in facts.items()}

    def registered_projects(self, project_id=None):
        from .project_registry import project, projects

        if project_id is None:
            return projects()
        record = project(project_id)
        return [record] if record is not None else []

    def project_deletion_receipt(self, project_id, deleted_by):
        from .registry_store import get_registry_store

        entry = get_registry_store().get("project_deletions", project_id)
        return entry if entry and entry.get("deleted_by") == deleted_by else None

    def creation_workspace_dependencies(self, resource_id, *, creator, operation_id, payload, workspace_ids, scope_id):
        from .workspace.dependencies import recoverable_workspace_dependencies

        return recoverable_workspace_dependencies(
            resource_id, actor=creator, operation_id=operation_id, payload=payload,
            workspace_ids=_ids(workspace_ids), scope_id=scope_id,
        )

    def resident_creation_status(self, resource_id):
        from .creation import get_resource_creation, resource_creation_status

        self._identity.validate(resource_id, "resident")
        row = get_resource_creation(resource_id)
        return {"request": row["payload"], "status": resource_creation_status(row)}

    def lineage_creator(self, lineage_id):
        self._identity.validate(lineage_id, "lineage")
        record = self._collaboration.get(lineage_id)
        return str((record.get("attributes") or {}).get("created_by") or "")
