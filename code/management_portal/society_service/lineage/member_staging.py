"""Stage additional recipe members and publish them with their graph revision."""
from contextlib import ExitStack
from uuid import uuid4

from management_portal import permission_system
from ..creation_intents import operation_identity
from ..resident.registration_domain import prepare_lineage_registration


class MemberStaging(ExitStack):
    def __init__(self, actor, *, preview=False):
        super().__init__()
        self.actor = actor
        self.preview = preview
        self.records = {}
        self.publishers = []

    def add(self, body, key, spec):
        lineage_id = body["lineage_id"]
        title = spec.get("title") or key
        if self.preview:
            record = {"resident_id": "resident_" + uuid4().hex[:12], "title": title, "lineage_id": lineage_id}
        else:
            from .state import _lineage_dir
            if not permission_system.allows(self.actor, "CreateResident", {"lineage_id": lineage_id}):
                raise PermissionError("创建语义节点需要此 Lineage 的 CreateResident 权限")
            runtime = dict(spec.get("settings") or {})
            reporting = runtime.pop("reporting", spec.get("reporting"))
            payload = {"title": title, "lineage_id": lineage_id,
                       "backend": spec.get("provider", ""), "backend_route_id": spec.get("account", ""),
                       "runtime_settings": runtime, **({"reporting": reporting} if reporting is not None else {}),
                       "lineage_folder_path": str(_lineage_dir(lineage_id).resolve(strict=False)),
                       "project_id": body.get("project_id") or "", "lineage_title": body.get("title") or ""}
            record, publish = self.enter_context(prepare_lineage_registration(
                payload, self.actor, operation_id=operation_identity() + ":member:" + key))
            self.publishers.append(publish)
        rid = record["resident_id"]
        self.records[rid] = record
        body["nodes"].append({"id": rid, "title": title, **{field: spec[field] for field in
                              ("control_kind", "control_settings", "x", "y") if field in spec}})
        return rid

    def publish(self, connection):
        for publish in self.publishers:
            publish(connection)
