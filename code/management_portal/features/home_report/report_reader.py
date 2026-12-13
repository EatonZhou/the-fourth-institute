"""Authorized registry and revision reads without presentation or task orchestration."""
import copy
import hashlib
import json
from pathlib import Path
import re

from management_common.portal.paths import path as portal_path
from management_portal.resources.registry_store import get_registry_store
from .explanation_package import load
from .report import reauthorize

COLLECTION = "report"
ORIGINS = "report_origin"
EXPLANATIONS = "report_explanation"
IDENTITY = re.compile(r"report_[0-9a-f]{12}")


def require_permission(actor, instruction, resource_id):
    from management_portal import permission_system
    parameter = "address" if instruction == "ReadResource" else "resource_id"
    if not actor or resource_id not in permission_system.permitted_ids(actor, instruction, parameter, [resource_id]):
        raise PermissionError("无权访问此汇报")


def revision_number(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,8}", str(value)):
        raise ValueError("汇报版本必须是正整数")
    return int(value)


class ReportReader:
    def __init__(self, *, registry=None, root=None, authorize=None, read=None):
        self.registry = registry or get_registry_store()
        self.root = Path(root) if root is not None else portal_path("features") / "home-reports"
        self.authorize = authorize or require_permission
        self.read = read

    @staticmethod
    def origin_id(actor, key):
        if not actor or not isinstance(key, str) or not re.fullmatch(r"home-message/v1:[a-f0-9]{64}|home-request/v1:[a-f0-9-]{32,36}", key):
            raise ValueError("需要稳定的origin_key")
        return hashlib.sha256(json.dumps([actor, key], ensure_ascii=False).encode()).hexdigest()

    def origin_binding(self, actor, key):
        binding = self.registry.get(ORIGINS, self.origin_id(actor, key))
        if not binding:
            raise FileNotFoundError("此请求尚未生成持久汇报")
        if self.registry.get(COLLECTION,binding['report_id']) is None:
            from management_portal.resources.errors import ResourceOperationError
            raise ResourceOperationError('report.deleted','此请求的汇报已删除；新汇报需要新的请求',410)
        return binding

    def directory(self, identifier):
        if not IDENTITY.fullmatch(str(identifier)):
            raise ValueError("汇报ID无效")
        path = self.root / identifier
        if path.is_symlink() or self.root.is_symlink():
            raise PermissionError("汇报目录不能是符号链接")
        return path

    def record(self, identifier):
        self.directory(identifier)
        record = self.registry.get(COLLECTION, identifier)
        if not record:
            raise FileNotFoundError("汇报不存在或已删除")
        return record

    def get(self, identifier, actor, revision=None):
        record = self.record(identifier)
        self.authorize(actor, "ReadResource", identifier)
        number = revision_number(record["revision"] if revision is None else revision)
        stored = record["revisions"].get(str(number))
        if stored is None:
            raise FileNotFoundError("汇报版本不存在")
        snapshot = copy.deepcopy(stored["report"])
        if snapshot.get('content_kind') == 'explanation':
            load(snapshot['explanation_target'], actor)
        else:
            reauthorize(snapshot, actor=actor, read=self.read)
        return record, number, snapshot
