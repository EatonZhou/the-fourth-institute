from __future__ import annotations
from management_common.portal.paths import path as portal_path

import re
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any


from management_common.principal.principal_core import actor_principal
from management_common.instance.locations import current_instance
from management_portal.permission_system.access.portal_access_control import get_portal_access_store
from management_portal.resources import project_registry

from .common import canonical_record
from ..creation import Creation

if TYPE_CHECKING:
    from ..service import ResourceService


PROJECTS_ROOT = portal_path('projects')
PROJECT_TYPE_ALIASES = {
    "company": "company",
    "company_project": "company",
    "公司": "company",
    "公司项目": "company",
    "academic": "academic",
    "academic_project": "academic",
    "research": "academic",
    "paper": "academic",
    "学术": "academic",
    "学术项目": "academic",
    "personal": "personal",
    "personal_project": "personal",
    "个人": "personal",
    "个人项目": "personal",
    "other": "other",
    "其它": "other",
    "其他": "other",
    "其他项目": "other",
    "non_academic": "company",
}
UPDATABLE_FIELDS = frozenset({"status", "ddl", "project_type", "description", "tags"})


# These fields historically use str(value or '') and tags also accept arrays.
# Keep that coercion explicit instead of imposing a new string-only API.
_JSON_TYPES = ["string", "number", "boolean", "array", "object", "null"]
_PROJECT_TYPE = {
    "type": _JSON_TYPES,
    "description": "项目类型；空值默认 company，英文别名忽略大小写。别名：" + ", ".join(PROJECT_TYPE_ALIASES),
    "pattern": r"^\s*(?:" + "|".join(
        "".join(f"[{c.lower()}{c.upper()}]" if c.isascii() and c.isalpha() else re.escape(c)
                for c in key) for key in PROJECT_TYPE_ALIASES) + r")?\s*$",
}
REGISTER_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "创建 Project；未使用的扩展字段沿用忽略行为，目录、动态状态词表和授权仍由项目领域检查。",
    "required": ["id"], "additionalProperties": True,
    "properties": {
        "id": {"type": _JSON_TYPES, "description": "项目 ID；文本转换后 1–80 个中文、字母、数字或 _ . @ + -。",
               "pattern": r"^\s*[\w.@+\-]{1,80}\s*$",
               "not": {"enum": [None, False, 0, [], {}]}},
        "language": {"type": "string", "enum": ["en", "zh-CN"], "default": "zh-CN", "description": "种子文档语言。"},
        "project_type": _PROJECT_TYPE,
        "description": {"type": _JSON_TYPES, "description": "项目说明；沿用文本转换并去首尾空白。"},
        "ddl": {"type": _JSON_TYPES, "description": "截止说明；沿用文本转换。"},
        "status": {"type": _JSON_TYPES, "description": "当前状态词表中的值；空值默认 active，动态词表在事务中检查。"},
        "path": {"type": _JSON_TYPES, "description": "省略或空值使用固定目录；提供时须与 projects 区域下 ID 对应目录一致。"},
        "tags": {"type": _JSON_TYPES, "description": "标签数组或逗号、中文逗号、空白分隔字符串；沿用元素文本转换、去空白和去重。"},
    },
}
UPDATE_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "按 field 修改一个项目属性；未使用扩展字段仍忽略，value 省略或 null 沿用原默认处理。",
    "required": ["field"], "additionalProperties": True,
    "properties": {
        "field": {"type": "string", "pattern": r"^\s*(?:" + "|".join(sorted(UPDATABLE_FIELDS)) + r")\s*$", "description": "status、ddl、project_type、description 或 tags。"},
        "value": {"type": _JSON_TYPES, "description": "新值；tags 接受数组和分隔文本，其他字段沿用文本转换；动态状态及类型别名由领域规范化。"},
    },
    "allOf": [{"if": {"properties": {"field": {"pattern": r"^\s*project_type\s*$", "description": "选择项目类型的别名规范化分支。"}}},
               "then": {"properties": {"value": _PROJECT_TYPE}}}],
}


def _load_registry() -> dict[str, Any]:
    return project_registry.load()


def load_projects_payload() -> dict[str, Any]:
    return _load_registry()


def _registry_value_for_path(path: Path) -> str:
    return current_instance().reference(path.resolve(strict=False))


def _project_root_for_id(project_id: str) -> Path:
    return (PROJECTS_ROOT / project_id).resolve(strict=False)


def _path_payload_matches_project_root(
    raw_path: object,
    project_root: Path,
) -> bool:
    clean_path = str(raw_path or "").strip()
    if not clean_path:
        return True
    return project_registry.runtime_path(clean_path) == project_root


def _clean_project_id(value: object) -> str:
    project_id = str(value or "").strip()
    if not project_registry.PROJECT_ID.fullmatch(project_id):
        raise ValueError(
            "project id must use 1-80 letters (Chinese included), digits, _ . @ + -"
        )
    return project_id


def _clean_project_tags(value: object) -> list[str]:
    raw_items = (
        value
        if isinstance(value, list)
        else re.split(r"[,，\s]+", str(value or ""))
    )
    tags: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        tag = re.sub(r"\s+", "", str(raw or "").strip())
        if not tag or tag in seen:
            continue
        tags.append(tag)
        seen.add(tag)
    return tags


def register_project(
    payload: dict[str, Any],
    *,
    actor: str = "",
    automatic: bool = False,
    access_store: Any | None = None,
) -> dict[str, Any]:
    del automatic
    clean_actor = str(actor or "").strip()
    if clean_actor and actor_principal(clean_actor).kind == "user":
        access = access_store or get_portal_access_store()
        creator = access.user(clean_actor)
        if not creator.get("configured") or creator.get("status") != "active":
            raise PermissionError("Project creation requires an active Portal user")
    return create_project(payload, actor=clean_actor)


def _tag_folders_from_doc(doc: dict[str, Any]) -> list[str]:
    tag_vocab = doc.get("tag_vocab")
    folders: list[str] = []
    seen: set[str] = set()
    for item in tag_vocab if isinstance(tag_vocab, list) else []:
        if not isinstance(item, dict):
            continue
        folder = str(item.get("folder") or "").strip().strip("/")
        if not folder or folder in seen:
            continue
        folders.append(folder)
        seen.add(folder)
    return folders


def normalize_project_type(value: object) -> str:
    raw = str(value or "company").strip()
    normalized = PROJECT_TYPE_ALIASES.get(raw.lower()) or PROJECT_TYPE_ALIASES.get(
        raw
    )
    if not normalized:
        raise ValueError(
            "project type must be one of: company, academic, personal, other"
        )
    return normalized


def _write_project_seed_files(
    project_root: Path,
    project_id: str,
    description: str,
    project_type: str,
    tag_folders: list[str],
    language: str = "zh-CN",
) -> None:
    from management_portal.resources.workspace_seed import create_workspace_folder

    normalize_project_type(project_type)
    directories = [
        project_root / "agents",
        project_root / "knowledge_base",
    ]
    directories.extend(
        project_root / "knowledge_base" / folder for folder in tag_folders
    )
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True)

    create_workspace_folder(project_root / "workspace", "Project", description=description, language=language)

    # Summary is Project content, separate from the owned Workspace's README.
    # Write it only in Creation's staging directory; completed retries do not
    # seed again and therefore cannot overwrite a maintainer's later edits.
    english = language == "en"
    goals, structure, current = (
        ("Project goals", "Directory structure", "Current status") if english
        else ("项目目标", "目录结构", "当前状态")
    )
    summary = (
        f"# {project_id}\n\n## 1. {goals}\n"
        f"{description or ('[To be completed]' if english else '[待补充]')}\n\n"
        f"## 2. {structure}\n"
        "- `workspace/`\n- `agents/`\n- `knowledge_base/`\n\n"
        f"## 3. {current}\nactive\n"
    )
    (project_root / "summary.md").write_text(summary, encoding="utf-8")


def _project_record(project_id: str) -> dict[str, Any]:
    target = str(project_id or "").strip()
    if not target:
        raise ValueError("Missing project id.")
    for item in load_projects_payload().get("projects") or []:
        if isinstance(item, dict) and str(item.get("id") or "").strip() == target:
            return item
    raise KeyError("Project not found.")


def _resolved_project_root(project: dict[str, Any]) -> Path:
    resolved_root = project_registry.runtime_path(project.get("path"))
    if resolved_root is None:
        raise ValueError(f"project path missing: {project.get('id')}")
    projects_root = PROJECTS_ROOT.resolve(strict=False)
    if not resolved_root.is_relative_to(projects_root):
        raise PermissionError("Project path is outside the projects root.")
    return resolved_root


class _ProjectCreation(Creation):
    """Project names are reusable; durable creation operation IDs are not."""
    @contextmanager
    def prepare(self, artifacts):
        from .. import project_deletion_effects as effects
        from ..directory.registrations import is_deleted
        from management_common.resource.lifecycle import LifecycleStore
        with effects.exclusive(self.resource_id):
            self._retire_previous = None
            if is_deleted(self.resource_id):
                self._previous_lifecycle = LifecycleStore()
                with self.retire_previous_instance() as retire:
                    self._retire_previous = retire
                    with super().prepare(artifacts):
                        yield self
            else:
                with super().prepare(artifacts):
                    yield self

    def _prepare_identity(self, connection):
        from ..directory.registrations import is_deleted, PROJECTION_RELEASES
        from ..registry_store import get_registry_store
        if not is_deleted(self.resource_id, connection=connection):
            return
        if self._retire_previous is None:
            raise RuntimeError('Project was deleted during creation; retry with a new operation')
        registry = get_registry_store()
        with registry.writer(project_registry.COLLECTION, 'project_deletions', 'project_instance_history',
                             PROJECTION_RELEASES, connection=connection) as writer:
            doc = writer.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) or {}
            entry = writer.get('project_deletions', self.resource_id)
            if any(item.get('id') == self.resource_id for item in doc.get('projects', [])):
                raise FileExistsError(self.resource_id)
            if (not entry or entry.get('project_id') != self.resource_id
                    or entry.get('effects', {}).get('status') != 'complete'
                    or writer.get(PROJECTION_RELEASES, self.resource_id) is not None):
                raise RuntimeError('Previous Project deletion effects are pending')
            if any(row['status'] != 'completed' for row in self.queue.status(
                    owner_id=self.resource_id, connection=connection)):
                raise RuntimeError('Previous Project directory cleanup is pending')
            self._previous_lifecycle.prepare_name_reuse(self.resource_id, connection=connection)
            self._retire_previous(connection)
            # The deletion audit and old operation remain immutable history.
            # Clearing the name and persisting its new intent commit together.
            writer.put('project_instance_history', self.key, entry)
            connection.execute(f'DELETE FROM "{registry.database.schema}".deleted_identities '
                               'WHERE resource_id=%s', (self.resource_id,))


def create_project(
    payload: dict[str, Any],
    *,
    actor: str = "",
    operation_id: str = "",
) -> dict[str, Any]:
    from management_portal import permission_system

    project_id = _clean_project_id(payload.get("id"))
    language = payload.get("language", "zh-CN")
    if language not in {"en", "zh-CN"}:
        raise ValueError("Project template language must be en or zh-CN")
    description = str(payload.get("description") or "").strip()
    project_type = normalize_project_type(payload.get("project_type"))
    ddl = str(payload.get("ddl") or "").strip()
    tags = _clean_project_tags(payload.get("tags"))
    status = str(payload.get("status") or "active").strip() or "active"
    project_root = _project_root_for_id(project_id)
    if not _path_payload_matches_project_root(payload.get("path"), project_root):
        raise ValueError(f"Project path is fixed: {PROJECTS_ROOT / project_id}")
    if not project_root.is_relative_to(PROJECTS_ROOT.resolve(strict=False)):
        raise PermissionError(f"Project path must be under {PROJECTS_ROOT}.")

    from ..directory.registrations import directory_writer
    creation = _ProjectCreation(project_id, actor=actor, payload=payload, operation_id=operation_id)

    def place(document: dict[str, Any], connection: Any) -> None:
        # The Project and its place in the permission trees commit together (decision_b820faf42218 §5.7).
        saved = next(item for item in document["projects"] if item.get("id") == project_id)
        with creation.registration(connection):
            permission_system.sync_resource({**saved, "resource_id": project_id}, resource_type="project", connection=connection)
            from management_portal.resources.workspace_seed import register_owned_workspace
            register_owned_workspace(project_id, PROJECTS_ROOT / project_id / "workspace", creation, connection)

    with creation.prepare([(PROJECTS_ROOT / project_id, 'directory')]):
        if creation.completed:
            record = _project_record(project_id)
            return canonical_record(project_id, {'project': record, 'project_root': str(current_instance().resolve(record['path']))})
        document = _load_registry()
        if any(item.get('id') == project_id for item in document['projects']):
            raise FileExistsError('Project identity is already registered: ' + project_id)
        project_registry.require_name_available(project_id)
        status_vocab = document['status_vocab']
        if status_vocab and status not in {str(item) for item in status_vocab}:
            raise ValueError(f"Unknown project status: {status}")
        creation.publish(lambda index, stage: _write_project_seed_files(
            stage, project_id, description, project_type, _tag_folders_from_doc(document), language))
        project_root, = creation.paths
        with directory_writer(project_registry.COLLECTION), project_registry.mutate(before_commit=place) as doc:
            projects = doc["projects"]
            if any(
                isinstance(item, dict)
                and str(item.get("id") or "").strip() == project_id
                for item in projects
            ):
                raise FileExistsError(f"Project id already exists: {project_id}")
            registry_value = _registry_value_for_path(project_root)
            if any(
                isinstance(item, dict)
                and str(item.get("path") or "").strip() == registry_value
                for item in projects
            ):
                raise FileExistsError(
                    f"Project path already registered: {registry_value}"
                )
            status_vocab = doc["status_vocab"]
            if status_vocab and status not in {str(item) for item in status_vocab}:
                raise ValueError(f"Unknown project status: {status}")
            record = {
                "id": project_id,
                "directory": {"owner_id": project_id},
                "status": status,
                "project_type": project_type,
                "description": description,
                "path": registry_value,
                "ddl": ddl,
                "tags": tags,
                **permission_system.creation_fields(actor),
            }
            projects.append(record)

    public_record = dict(record)
    return canonical_record(
        project_id,
        {
            "project": public_record,
            "project_root": str(project_root),
        },
    )


def update_project(
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    field = str(payload.get("field") or "").strip()
    if field not in UPDATABLE_FIELDS:
        raise ValueError(f"Unsupported Project field: {field}")
    value: str | list[str] = str(payload.get("value") or "")
    if field == "project_type":
        value = normalize_project_type(value)
    elif field == "description":
        value = value.strip()
    elif field == "tags":
        value = _clean_project_tags(payload.get("value"))

    with project_registry.mutate() as data:
        projects = data.get("projects")
        if not isinstance(projects, list):
            raise KeyError("Project not found.")
        if field == "status":
            status_vocab = (
                data.get("status_vocab")
                if isinstance(data.get("status_vocab"), list)
                else []
            )
            if status_vocab and value not in {
                str(item) for item in status_vocab
            }:
                raise ValueError(f"Unknown project status: {value}")
        project = next(
            (
                item
                for item in projects
                if isinstance(item, dict)
                and str(item.get("id") or "").strip() == project_id
            ),
            None,
        )
        if project is None:
            raise KeyError("Project not found.")
        project[field] = value
        public_record = dict(project)
    return canonical_record(project_id, public_record)


def project_summary(
    project_id: str,
) -> dict[str, Any]:
    project = _project_record(project_id)
    display_id = str(project.get("id") or "").strip()
    projects_root = PROJECTS_ROOT.resolve(strict=False)
    resolved_root = _resolved_project_root(project)

    summary_path = (resolved_root / "summary.md").resolve(strict=False)
    if not summary_path.is_relative_to(projects_root):
        raise PermissionError(
            "Project summary path is outside the projects root."
        )
    exists = summary_path.is_file()
    text = (
        summary_path.read_text(encoding="utf-8", errors="replace")
        if exists
        else ""
    )
    return canonical_record(
        display_id,
        {
            "path": str(resolved_root),
            "summary_path": str(summary_path),
            "project_type": str(project.get("project_type") or ""),
            "exists": exists,
            "text": text,
        },
    )


def save_project_summary(
    project_id: str,
    text: str,
) -> dict[str, Any]:
    payload = project_summary(project_id)
    summary_path = Path(str(payload.get("summary_path") or "")).resolve(
        strict=False
    )
    projects_root = PROJECTS_ROOT.resolve(strict=False)
    if not summary_path.is_relative_to(projects_root):
        raise PermissionError(
            "Project summary path is outside the projects root."
        )
    if not summary_path.parent.is_dir():
        raise FileNotFoundError("Project directory not found.")
    summary_path.write_text(str(text or ""), encoding="utf-8")
    return project_summary(project_id)


def install_mutation_provider(service: "ResourceService") -> None:
    def register(
        payload: dict[str, Any],
        *,
        actor: str = "",
        automatic: bool = False,
    ) -> dict[str, Any]:
        return register_project(
            payload,
            actor=actor,
            automatic=automatic,
        )

    def update(
        resource_id: str,
        payload: dict[str, Any],
        *,
        actor: str = "",
    ) -> dict[str, Any]:
        del actor
        return update_project(
            resource_id,
            payload,
        )

    def unregister(resource_id: str, *, actor: str = "") -> dict[str, Any]:
        # DeleteProject removes the registry entry, Lineages and folder first;
        # this only deletes the record and the authorization resource after it.
        del actor
        try:
            _project_record(resource_id)
        except KeyError:
            return {"resource_id": str(resource_id), "status": "deleted"}
        raise ValueError("Project 只能用 DeleteProject 删除")

    service.register_mutation_provider(
        "project",
        register_contract=REGISTER_CONTRACT,
        update_contract=UPDATE_CONTRACT,
        register=register,
        update=update,
        unregister=unregister,
    )






def move_knowledge_items(service, project_id, items, *, actor, operation_id=""):
    from management_portal.resources.knowledge_move import move_knowledge

    project_id = service._named_operation_target(project_id, {"project"}, actor=actor,
                                                  instruction="MoveKnowledgeItems", argument="project_id")
    return move_knowledge(project_id, {"items": items, "operation_id": operation_id}, actor=actor,
                          project_batch=service._index().project_relocated)
