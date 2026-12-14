from __future__ import annotations
from management_common.clock import utc_now

from management_common.tasks import store as task_store

from . import tables, generation_storage, reading_state
from management_common.state import reads

from management_common.principal.principal_core import is_user_or_resident

import copy
import hashlib
import json
import re
from contextlib import contextmanager

from management_common.portal.database import portal_database
from management_common.clock import utc_now_iso
from .errors import ProjectionError
from management_portal.permission_system.access.portal_access_control import is_active_user_or_resident


IDENTITY = re.compile(r"^workbench_[0-9a-f]{12}$")
ALIAS = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
from management_portal.web.frontend_manifest import CORE_BUILTINS as CORE_BUILTINS, builtins
# Directory stars live with the other personal favorites (presentation_store).
FAVORITE_SURFACE = "workbench"
DEFINITION_FIELDS = frozenset({
    "title", "description", "html", "bindings", "navigation", "manifest", "panels", "application", "project_ids",
})


def _changeable(actor: str, app_ids) -> set[str]:
    """The workbenches UpdateResource would let the actor change."""
    from management_portal import permission_system

    return permission_system.permitted_ids(actor, "UpdateResource", "resource_id", list(app_ids))


def _readable(actor: str, app_ids) -> set[str]:
    from management_portal import permission_system

    return permission_system.permitted_ids(actor, "ResolveResource", "address", list(app_ids))


def readable_projects(actor: str, project_ids) -> set[str]:
    """The Projects GetProject would let the actor read."""
    from management_portal import permission_system

    return permission_system.permitted_ids(actor, "GetProject", "project_id", sorted({str(item) for item in project_ids if item}))


def definition_changes(value: dict) -> dict:
    return {key: item for key, item in value.items() if key in DEFINITION_FIELDS}


def validate_manifest(value: dict) -> dict:
    result = copy.deepcopy(value)
    if not isinstance(result, dict):
        raise ProjectionError("projection.invalid", "工作台定义必须是对象")
    if not str(result.get("title") or "").strip() or len(str(result["title"])) > 120:
        raise ProjectionError("projection.title", "请输入 1–120 字的工作台名称")
    if result.get("navigation", "menu") not in {"menu", "top", "hidden"}:
        raise ProjectionError("projection.navigation", "导航位置无效")
    if result.get("builtin") and result["builtin"] not in builtins():
        raise ProjectionError("projection.builtin", "未知的内置工作台类型")
    source = result.get("html", "")
    if not isinstance(source, str) or len(source.encode()) > 400_000:
        raise ProjectionError("projection.source", "页面源码须小于 400 KB")
    if source:
        from .content import ContentTemplateError, validate_content
        try:
            validate_content(source)
        except ContentTemplateError as error:
            raise ProjectionError("projection.template", str(error)) from error
    bindings = result.get("bindings", {})
    if not isinstance(bindings, dict) or len(bindings) > 256:
        raise ProjectionError("projection.bindings", "最多关联 256 个 Lineage")
    for alias, binding in bindings.items():
        if not ALIAS.fullmatch(alias) or not isinstance(binding, dict):
            raise ProjectionError("projection.binding", "Lineage 别名格式无效")
        if not re.fullmatch(r"lineage_[0-9a-f]{12}", str(binding.get("lineage_id", ""))):
            raise ProjectionError("projection.binding", "请使用正式 Lineage ID")
        roles = binding.get("residents", {})
        if not isinstance(roles, dict) or len(roles) > 200:
            raise ProjectionError("projection.roles", "Resident 绑定格式无效")
        for role, resident in roles.items():
            if not isinstance(role, str) or not role or len(role) > 240 or not re.fullmatch(r"resident_[0-9a-f]{12}", str(resident)):
                raise ProjectionError("projection.resident", "Resident 绑定格式无效")
        events = binding.get("events", {})
        if not isinstance(events, dict) or len(events) > 200:
            raise ProjectionError("projection.events", "流程入口绑定格式无效")
        for name, event_id in events.items():
            if not ALIAS.fullmatch(name) or not isinstance(event_id, str) or not event_id.startswith("event_source_"):
                raise ProjectionError("projection.events", "请使用有效的流程别名和 Event Source ID")
    result["bindings"] = bindings
    if result.get("manifest") is not None:
        from .content import ContentTemplateError
        from .page import validate_page, validate_application
        try:
            if source:
                raise ContentTemplateError("v2 页面只使用清单和面板源码，html 必须为空")
            if result.get("application") is not None:
                validate_application(result["application"])
            validate_page(result["manifest"], result.get("panels", {}), bindings, result.get("application"))
            result.setdefault("panels", {})
        except ContentTemplateError as error:
            raise ProjectionError("projection.manifest", str(error)) from error
    elif result.get("panels"):
        raise ProjectionError("projection.manifest", "面板源码需要 v2 页面清单")
    elif result.get("application") is not None:
        raise ProjectionError("projection.manifest", "应用包需要 v2 页面清单")
    result["navigation"] = result.get("navigation", "menu")
    return result


class Store:
    def registered_role_targets(self, resident_ids: list[str]) -> list[dict]:
        """Return role targets bound in each native application's published revision."""
        if not resident_ids:
            return []
        with self.database.read_current() as db:
            rows = db.execute(
                "SELECT DISTINCT t.target_id AS resident_id,a.native_entrypoint AS application,t.name, b.lineage_id "
                "FROM apps a "
                "JOIN binding_targets t ON t.app_id=a.id AND t.revision=a.published "
                "JOIN bindings b ON b.app_id=t.app_id AND b.revision=t.revision AND b.alias=t.alias "
                "WHERE a.native_entrypoint IS NOT NULL AND t.kind='residents' AND t.target_id=ANY(%s)", (resident_ids,),
            ).fetchall()
        from .personal_bindings import personal_scope
        return [dict(row) for row in rows if not personal_scope(row['name'])]

    def __init__(self):
        self.database = portal_database(schema="workbenches")

    def install(self):
        """Install the Workbench declarations before serving Resource requests."""
        from management_portal.society_service.workflow.workflow_bindings_store import create_schema as install_bindings
        with self.database.install_schema() as connection:
            connection.executescript(tables.DDL)
            connection.executescript(generation_storage.DDL)
            install_bindings(connection)
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS preferences (
                    actor TEXT NOT NULL, app_id TEXT NOT NULL, data JSONB NOT NULL,
                    PRIMARY KEY(actor, app_id)
                );
                CREATE TABLE IF NOT EXISTS role_requests (
                    workbench_id TEXT NOT NULL, lineage_id TEXT NOT NULL,
                    slot_id TEXT NOT NULL, actor TEXT NOT NULL, data JSONB NOT NULL,
                    PRIMARY KEY(workbench_id, lineage_id, slot_id)
                );
            """)

    @contextmanager
    def connect(self):
        with self.database.connect() as connection:
            yield connection

    def lock(self, scope: str):
        digest = hashlib.sha256(("workbench:" + scope).encode()).digest()
        return self.database.advisory_lock(
            int.from_bytes(digest[:8], "big", signed=True)
        )

    def role_request(
        self, workbench_id: str, lineage_id: str, slot_id: str
    ) -> dict:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT actor,data FROM role_requests "
                "WHERE workbench_id=%s AND lineage_id=%s AND slot_id=%s",
                (workbench_id, lineage_id, slot_id),
            ).fetchone()
        return {"actor": row["actor"], **row["data"]} if row else {}

    def forget_role_request(self, workbench_id: str, lineage_id: str, slot_id: str) -> None:
        """Forget a role creation whose Resident was deleted, so the role can be created again."""
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM role_requests WHERE workbench_id=%s AND lineage_id=%s AND slot_id=%s",
                (workbench_id, lineage_id, slot_id),
            )

    def save_role_request(
        self,
        workbench_id: str,
        lineage_id: str,
        slot_id: str,
        actor: str,
        state: dict,
    ) -> None:
        encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        with self.connect() as connection:
            result = connection.execute(
                "INSERT INTO role_requests(workbench_id,lineage_id,slot_id,actor,data) "
                "VALUES (%s,%s,%s,%s,%s) "
                "ON CONFLICT(workbench_id,lineage_id,slot_id) DO UPDATE "
                "SET data=excluded.data WHERE role_requests.actor=excluded.actor",
                (workbench_id, lineage_id, slot_id, actor, encoded),
            )
            if result.rowcount != 1:
                raise ProjectionError(
                    "projection.creation_actor_mismatch",
                    "角色创建请求主体不匹配；请核对原请求回执",
                    409,
                )

    @staticmethod
    def _require_live_manifest(connection, resource_id, data):
        from management_portal.resources.deleted_identity_boundary import require_live_identity
        parents = [rid for binding in data.get('bindings', {}).values()
                   for rid in [binding['lineage_id'], *binding.get('residents', {}).values()]]
        parents.extend(data.get('project_ids', ()))
        require_live_identity(connection, resource_id, parents=parents)

    @staticmethod
    def _check_project_destinations(connection, projects):
        if not projects:
            return
        from management_portal.resources.project_registry import project_ids_in_transaction

        existing = project_ids_in_transaction(connection)
        for project in projects:
            if project not in existing:
                raise ProjectionError("projection.project_not_found", f"Project 不存在：{project}", 404)

    def create(self, resource_id: str, payload: dict, actor: str) -> dict:
        from management_common.directory.retention import RetentionStore
        retention = RetentionStore()
        if not actor or not IDENTITY.fullmatch(resource_id):
            raise ProjectionError("projection.identity", "工作台身份无效")
        if "application_build" in payload:
            raise ProjectionError("projection.application_build", "构建回执只能由宿主生成")
        data = validate_manifest(payload)
        self.prepare_application(data, actor)
        builtin = str(data.get("builtin") or resource_id)
        data.update(workbench_id=resource_id, created_by=actor, created_at=utc_now_iso(), updated_at=utc_now_iso())
        with self.connect() as connection:
            retention.queue.lock(connection)
            self._require_live_manifest(connection, resource_id, data)
            self._check_project_destinations(connection, data.get("project_ids", ()))
            connection.execute('INSERT INTO apps VALUES (%s,%s,%s,1,NULL,%s,%s,%s)',
                               (resource_id,actor,builtin,data['created_at'],data['updated_at'],data['navigation']))
            tables.save_version(connection, resource_id, 1, data)
            from management_portal.resources.registration import complete_reserved
            complete_reserved(resource_id, connection)
        return self.get(resource_id, actor)

    @contextmanager
    def _readable_application(self, app_id: str, actor: str):
        # Read access depends only on the stable ID. Never wait on the
        # permission service while holding the Workbench row lock.
        allowed = self.authorized({"workbench_id": app_id}, actor, "read")
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM apps WHERE id=%s FOR SHARE',
                                     (app_id,)).fetchone()
            if row is None:
                raise ProjectionError("projection.not_found", "工作台不存在或已删除", 404)
            if not allowed:
                raise PermissionError("无权访问此工作台")
            yield connection, row

    def get(self, app_id: str, actor: str, *, published: bool = False) -> dict:
        with self._readable_application(app_id, actor) as (connection, row):
            if published and row["published"] is None:
                raise ProjectionError("projection.unpublished", "工作台尚未发布，请先预览并发布", 409)
            return self._manifest(connection, row, row["published"] if published else row["revision"])

    @staticmethod
    def _manifest(connection, row, revision=None):
        return {**tables.manifest(connection, row, revision), "revision": row["revision"],
                "published_revision": row["published"]}

    def resume_registration(self, app_id: str, actor: str) -> dict:
        """Complete an existing app's reserved registration under its row lock."""
        from management_portal.resources.registration import complete_reserved
        with self._readable_application(app_id, actor) as (connection, row):
            data = self._manifest(connection, row)
            complete_reserved(app_id, connection)
            return data

    def list(self, actor: str, *, catalog: bool = False, lineage_id: str = "") -> list[dict]:
        """The directory: the built-in entries, workbenches of Projects the actor
        may read and those the actor may change, subject to each Workbench's
        own read permission, including built-in entries. Drafts are listed only to
        those who may change them; nobody else can use an unpublished page.

        Catalog reads return the displayed version with current rights and
        navigation. Other callers receive the complete current definition.
        """
        if not is_user_or_resident(actor):
            return []
        try:
            return self._directory(actor, catalog=catalog, lineage_id=lineage_id)
        except ProjectionError as error:
            if error.code != "projection.revision":
                raise
            # Publication may prune an old version during authorization. Start
            # over once, including the visibility checks for the new selection.
            return self._directory(actor, catalog=catalog, lineage_id=lineage_id)

    def _directory(self, actor: str, *, catalog: bool, lineage_id: str) -> list[dict]:
        # Filter on the displayed bindings, but check the current Project links.
        # Keep the exact version identifiers across the permission checks.
        condition = ""
        parameters = ()
        if lineage_id:
            condition = """WHERE EXISTS (
                SELECT 1 FROM bindings b WHERE b.app_id = a.id AND b.lineage_id = %s
                AND b.revision = CASE WHEN %s THEN COALESCE(a.published, a.revision) ELSE a.revision END
            )"""
            parameters = (lineage_id, catalog)
        with self.connect() as connection:
            rows = connection.execute(f"""
                SELECT a.id, a.revision, a.published, a.actor, a.builtin, a.navigation, a.created_at,
                       a.native_entrypoint IS NOT NULL AS native, v.project_ids
                FROM apps a JOIN versions v ON v.app_id = a.id AND v.revision = a.revision
                {condition}
                ORDER BY a.created_at DESC, a.id DESC
            """, parameters).fetchall()
        if not rows:
            return []
        changeable = _changeable(actor, (row["id"] for row in rows))
        projects = {project for row in rows if row["published"] and not row["native"] and row["id"] not in changeable
                    for project in row["project_ids"]}
        readable = readable_projects(actor, projects) if projects else set()
        candidates = [row for row in rows if row["id"] in changeable or
                      (row["published"] and (row["native"] or readable.intersection(row["project_ids"])))]
        # A Project, a native entry or a management grant never replaces the
        # workbench's own read check. Never keep these decisions across requests.
        allowed = _readable(actor, (row["id"] for row in candidates)) if candidates else set()
        visible = [row for row in candidates if row["id"] in allowed]
        if not visible:
            return []
        with self.connect() as connection:
            apps = tables.directory_manifests(connection, visible, catalog=catalog)
        if catalog:
            for app, row in zip(apps, visible):
                app.update(native=row["native"], allows={"UpdateResource": row["id"] in changeable})
        return apps

    def get_revision(self, app_id: str, actor: str, revision: int) -> dict:
        """Read an immutable revision under the current workbench permission."""
        with self._readable_application(app_id, actor) as (connection, row):
            if type(revision) is not int or revision < 1:
                raise ProjectionError("projection.revision", "工作台修订无效", 404)
            if revision > row["revision"]:
                raise ProjectionError("projection.revision", "工作台修订不存在", 404)
            data = tables.manifest(connection, row, revision)
        return {**data, "revision": revision, "published_revision": row["published"]}

    @staticmethod
    def prepare_application(data: dict, actor: str, current: dict | None = None) -> None:
        application = data.get("application")
        if application is None:
            data.pop("application", None)
            data.pop("application_build", None)
            return
        if current and application == current.get("application") and current.get("application_build", {}).get("status") == "ready":
            data["application_build"] = copy.deepcopy(current["application_build"])
            return
        from .application_build import build_application
        data["application_build"] = build_application(application, actor)
        if data["application_build"].get("status") != "ready":
            raise ProjectionError("projection.application_build", "应用包构建未成功；修订未保存")

    def builtin(self, name: str, actor: str) -> dict | None:
        with self.connect() as connection:
            row = connection.execute('SELECT id FROM apps WHERE native_entrypoint=%s', (name,)).fetchone()
        return self.get(row[0], actor, published=True) if row else None

    def activate_builtin(self, app_id: str, actor: str, *, previous_app_id: str, name: str = "",
                         expected_revision: int | None = None) -> dict:
        app = self.get(app_id, actor)
        self.require_write(app, actor)
        if expected_revision is not None and app["revision"] != expected_revision:
            raise ProjectionError("projection.activation_conflict", "工作台版本已变更，请重新发布并核对入口", 409)
        name = name or app.get("builtin")
        if name not in builtins() or app["published_revision"] != app["revision"]:
            raise ProjectionError("projection.activation", "只能启用已发布且与当前版本一致的业务工作台", 409)
        if app.get("builtin") and app["builtin"] != name:
            raise ProjectionError("projection.activation", "已登记的内置工作台不能改为其他入口", 409)
        if previous_app_id:
            self.require_write(self.get(previous_app_id, actor), actor)
        with self.connect() as connection:
            # Deletion and replacement both lock app rows in ID order. Only
            # the name needs an additional lock, including when still unbound.
            candidates = connection.execute(
                'SELECT id,revision,published,builtin FROM apps WHERE id=ANY(%s) ORDER BY id FOR UPDATE',
                ([app_id, previous_app_id],),
            ).fetchall()
            current = next((row for row in candidates if row["id"] == app_id), None)
            if current is None:
                raise ProjectionError("projection.not_found", "工作台不存在或已删除", 404)
            if current["revision"] != app["revision"] or current["published"] != app["revision"] or current["builtin"] != (app.get("builtin") or app_id):
                raise ProjectionError("projection.activation_conflict", "工作台版本已变更，请重新发布并核对入口", 409)
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':entrypoint:' || %s, 0))",
                               (name,))
            row = connection.execute('SELECT id FROM apps WHERE native_entrypoint=%s', (name,)).fetchone()
            actual = row[0] if row else ""
            if actual == app_id:
                return app
            if actual != previous_app_id:
                raise ProjectionError("projection.activation_conflict", "业务入口已变更，请重新核对原入口", 409)
            connection.execute('UPDATE apps SET native_entrypoint=NULL WHERE id=%s', (actual,))
            row = connection.execute('UPDATE apps SET builtin=%s,native_entrypoint=%s WHERE id=%s RETURNING *',
                                     (name, name, app_id)).fetchone()
            saved = self._manifest(connection, row)
        return self._read_saved(saved, actor)

    def _read_saved(self, saved, actor):
        # A later writer can commit before post-commit authorization finishes.
        # Generation receipts must identify this write's own revision.
        if not self.authorized(saved, actor, "read"):
            raise PermissionError("无权访问此工作台")
        return saved

    @staticmethod
    def updated_manifest(current: dict, payload: dict) -> dict:
        data = validate_manifest({**current, **definition_changes(payload)})
        data.pop("revision", None)
        data.pop("published_revision", None)
        data["updated_at"] = utc_now_iso()
        return data

    def update(self, app_id: str, payload: dict, actor: str, expected_revision: int) -> dict:
        from management_common.directory.retention import RetentionStore
        retention = RetentionStore()
        current = self.get(app_id, actor)
        self.require_write(current, actor)
        if current["revision"] != expected_revision:
            raise ProjectionError("projection.conflict", "工作台已被更新，请刷新后重试", 409)
        data = self.updated_manifest(current, payload)
        self.prepare_application(data, actor, current)
        revision = expected_revision + 1
        with self.connect() as connection:
            retention.queue.lock(connection)
            row = connection.execute('UPDATE apps SET revision=%s,updated_at=%s,navigation=%s WHERE id=%s AND revision=%s RETURNING *',
                                     (revision,data['updated_at'],data['navigation'],app_id,expected_revision)).fetchone()
            if row is None:
                raise ProjectionError("projection.conflict", "工作台已被更新，请刷新后重试", 409)
            if "project_ids" not in payload and data.get("project_ids"):
                # A rename can change membership without advancing the page revision.
                # The successful CAS holds the app row; inherit its live links now.
                data["project_ids"] = tables.version_projects(connection, app_id, expected_revision)
            self._require_live_manifest(connection, app_id, data)
            if "project_ids" in payload:
                self._check_project_destinations(connection, data["project_ids"])
            tables.save_version(connection, app_id, revision, data)
            saved = self._manifest(connection, row)
        return self._read_saved(saved, actor)

    def publish(self, app_id: str, actor: str, revision: int) -> dict:
        from .application_retention import reconcile
        from management_common.directory.retention import RetentionStore
        retention = RetentionStore()
        current = self.get(app_id, actor)
        self.require_write(current, actor)
        if current["revision"] != revision:
            raise ProjectionError("projection.conflict", "发布版本已变化，请重新预览", 409)
        validate_manifest(current)
        if current.get("application"):
            from .application_build import read_artifact
            build = current.get("application_build") or {}
            if build.get("status") != "ready" or build.get("commit") != current["application"]["commit"]:
                raise ProjectionError("projection.application_build", "只能发布构建成功的应用包修订", 409)
            for path in build.get("files", {}):
                read_artifact(build, path)
        if not current.get("builtin") and not current.get("manifest") and not current.get("html", "").strip():
            raise ProjectionError("projection.empty", "请先生成或填写页面源码")
        with self.connect() as connection:
            retention.queue.lock(connection)
            row = connection.execute('UPDATE apps SET published=%s WHERE id=%s AND revision=%s RETURNING *',
                                     (revision, app_id, revision)).fetchone()
            if row is None:
                raise ProjectionError("projection.conflict", "发布版本已变化，请重新预览", 409)
            tables.prune_versions(connection, app_id)
            reconcile(connection)
            saved = self._manifest(connection, row)
        return self._read_saved(saved, actor)

    def delete(self, app_id: str, actor: str) -> dict:
        from management_common.directory.retention import RetentionStore
        retention = RetentionStore()
        app = self.get(app_id, actor)
        self.require_write(app, actor)
        with self.database.transaction() as connection:
            retention.queue.lock(connection)
            self._delete_rows(connection, [app_id], actor)
        from management_portal.identity import presentation_store
        presentation_store.forget_favorite_target(FAVORITE_SURFACE, app_id)
        return {"deleted": app_id, "definition": app}

    def delete_project(self, project_id: str, *, connection, actor: str) -> list[str]:
        """Enlist current Project-owned workbenches in the Project transaction.

        The owner tables, rather than a possibly stale search index or an old
        published revision, decide membership. No second commit or permission
        check may separate this cascade from the already-authorized Project.
        """
        schema = self.database.schema
        rows = connection.execute(f'''SELECT a.id FROM "{schema}".apps a
            JOIN "{schema}".versions p ON p.app_id=a.id AND p.revision=a.revision
            WHERE %s=ANY(p.project_ids) ORDER BY a.id FOR UPDATE OF a''', (project_id,)).fetchall()
        ids = [row['id'] for row in rows]
        self._delete_rows(connection, ids, actor)
        return ids

    def _delete_rows(self, connection, app_ids, actor):
        """The common transactional owner boundary for direct and Project deletion."""
        if not app_ids:
            return
        from .application_retention import reconcile
        from management_portal.resources.directory.registrations import unregister_identity
        schema = self.database.schema
        locked = connection.execute(f'SELECT native_entrypoint FROM "{schema}".apps WHERE id=ANY(%s) ORDER BY id FOR UPDATE',
                                    (app_ids,)).fetchall()
        if any(row["native_entrypoint"] is not None for row in locked):
            raise ProjectionError("projection.active_entrypoint", "不能删除正在使用的权威业务入口；请先显式切换到已验证的工作台", 409)
        builds = [row[0] for row in connection.execute(
            f'SELECT build FROM "{schema}".versions WHERE build IS NOT NULL AND app_id=ANY(%s)', (app_ids,))]
        connection.execute(f'DELETE FROM "{schema}".apps WHERE id=ANY(%s)', (app_ids,))
        task_store.record(connection, generation_storage.GENERATION, match=task_store.Match(subjects=app_ids, states=task_store.OPEN_STATES),
                          terminal="cancelled", cancelled_at=task_store.NOW, values={"last_error": "所属工作台已删除"})
        connection.execute(f'DELETE FROM "{schema}".preferences WHERE app_id=ANY(%s)', (app_ids,))
        connection.execute(f'DELETE FROM "{schema}".role_requests WHERE workbench_id=ANY(%s)', (app_ids,))
        reconcile(connection, deleted_hashes=[build['artifact_hash'] for build in builds if build.get('artifact_hash')])
        for app_id in app_ids:
            reads.forget_conversation(connection, "workbench:" + app_id)
            unregister_identity(app_id, connection=connection, actor=actor)

    def require_write(self, app: dict, actor: str) -> None:
        if not self.authorized(app, actor, "manage"):
            raise PermissionError("无权修改此工作台")

    @staticmethod
    def authorized(app: dict, actor: str, operation: str) -> bool:
        if not is_user_or_resident(actor):
            return False
        if operation == "read":
            identifier = app["workbench_id"]
            return identifier in _readable(actor, [identifier])
        return app["workbench_id"] in _changeable(actor, [app["workbench_id"]])

    def job(self, job_id: str, actor: str, data: dict | None = None, *, active_only: bool = False) -> dict:
        with self.database.transaction() as connection:
            query = generation_storage.projection() + " WHERE g.id=%s"
            row = connection.execute(query + (' FOR UPDATE' if data is not None else ''), (generation_storage.GENERATION, job_id)).fetchone()
            if row:
                stored = generation_storage.decode(row)
                workbench_id = str(stored.get("workbench_id") or "")
                if not is_active_user_or_resident(actor):
                    raise PermissionError("无权访问生成任务")
                if data is not None and data.get("workbench_id", "") != workbench_id:
                    raise ProjectionError("projection.job_workbench", "生成任务所属工作台不能修改", 409)
            if data is not None:
                generation_storage.check_attempt(connection, job_id)
                data = {**data, "created_by": row["actor"] if row else actor}
                if row and (active_only and stored["status"] not in {"submitting", "running"}
                            or stored["status"] == "cancelled" and stored.get("error") == "所属工作台已删除"):
                    return stored
                if row is None:
                    from management_common.database.time import instant
                    app = connection.execute('SELECT id FROM apps WHERE id=%s FOR KEY SHARE',
                                             (data.get("workbench_id"),)).fetchone()
                    if not app:
                        raise ProjectionError("projection.job_workbench", "所属工作台已删除", 409)
                    generation_storage.enqueue_generation(
                        connection, job_id, instant(data.get("created_at")) or utc_now(), data["workbench_id"], actor
                    )
                if row and data == stored:
                    return stored
                generation_storage.save(connection, job_id, data["created_by"], data)
                if not row or (stored["status"], stored.get("error")) != (data["status"], data.get("error")):
                    generation_storage.update_task(connection, job_id, data)
                row = connection.execute(query, (generation_storage.GENERATION, job_id)).fetchone()
            if row is None:
                raise ProjectionError("projection.job_not_found", "生成任务不存在", 404)
            return generation_storage.decode(row)

    def resident_job(self, job_id: str, resident_id: str) -> dict:
        """Return a generation job only to the Resident assigned to execute it."""
        with self.connect() as connection:
            row = connection.execute(
                generation_storage.projection() + " WHERE g.id=%s", (generation_storage.GENERATION, job_id),
            ).fetchone()
        if row is None:
            raise ProjectionError("projection.job_not_found", "生成任务不存在", 404)
        data = generation_storage.decode(row)
        if data.get("resident_id") != resident_id:
            raise PermissionError("只有本次生成任务绑定的设计师可以提交结果")
        return {**data, "created_by": row["actor"]}

    def state(self, app_id: str, actor: str, value: dict | None = None, *, panel: str = "") -> dict:
        app = self.get(app_id, actor)
        if panel and panel not in {item['id'] for item in app.get('manifest', {}).get('sidebar', [])}:
            raise ProjectionError("projection.panel", "功能区不存在")
        key = 'workbench:' + app_id
        with self.connect() as connection:
            # Serialize SDK replacements and panel patches, including first writes.
            if not connection.execute("SELECT 1 FROM apps WHERE id=%s FOR KEY SHARE", (app_id,)).fetchone():
                raise ProjectionError("projection.not_found", "工作台不存在或已删除", 404)
            connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                               (f'projection-state:{reads.actor_key(actor)}:{app_id}',))
            row = connection.execute('SELECT data FROM preferences WHERE actor=%s AND app_id=%s',
                                     (actor, app_id)).fetchone()
            progress = reads.read_data(connection, actor, key).get('workbench', {})
            document = reading_state.restore(row[0] if row else {}, progress)
            if value is None:
                return document.get('panels', {}).get(panel, {}) if panel else document
            if not isinstance(value, dict):
                raise ProjectionError("projection.state", "页面偏好必须是 JSON 对象")
            document = {**document, 'panels': {**document.get('panels', {}), panel: value}} if panel else value
            if len(json.dumps(document, ensure_ascii=False).encode()) > 64_000:
                raise ProjectionError("projection.state_size", "页面偏好最多 64 KB")
            preferences, updated = reading_state.split(document)
            connection.execute('INSERT INTO preferences VALUES (%s,%s,%s) ON CONFLICT(actor,app_id) '
                               'DO UPDATE SET data=excluded.data', (actor, app_id, json.dumps(preferences)))
            if updated != progress:
                reads.merge_data(connection, actor, key, {'workbench': updated})
            return value

    def latest_generation(self, app_id: str, actor: str) -> dict | None:
        self.get(app_id, actor)
        with self.connect() as connection:
            row = connection.execute(
                generation_storage.projection() + " WHERE t.actor=%s AND t.subject=%s ORDER BY t.created_at DESC, g.id DESC LIMIT 1",
                (generation_storage.GENERATION, actor, app_id),
            ).fetchone()
            return generation_storage.decode(row) if row else None
