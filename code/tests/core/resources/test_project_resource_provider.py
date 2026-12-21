"""
:module: resource.service
"""
from __future__ import annotations

from tests.support.project_resource_provider_test_support import FakeAccessStore
from pathlib import Path

import pytest

from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources import project_registry
from management_portal.resources.providers import project
from tests.support.registry_support import put_registry_document, write_projects





def test_resident_project_creation_needs_no_human_administrator(monkeypatch):
    """Resident 创建项目无需人类管理员"""
    access = FakeAccessStore()
    monkeypatch.setattr(project, 'create_project', lambda payload, **_context: {'resource_id': payload['id']})
    result = project.register_project({'id': 'NewProject'}, actor='resident_0123456789ab', access_store=access)
    assert result == {'resource_id': 'NewProject'}
    assert access.updates == []


def test_resident_project_creation_preserves_accounts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Resident 创建项目保留用户账号状态"""
    write_projects("schema_version: 1\nprojects: []\n")
    access = PortalAccessStore()
    access.upsert_user("alice", actor="test", status="active")
    monkeypatch.setattr(project, "PROJECTS_ROOT", tmp_path / "Projects")

    result = project.register_project(
        {
            "id": "NewProject",
            "project_type": "company",
        },
        actor="resident_0123456789ab",
        access_store=access,
    )

    assert result["resource_id"] == "NewProject"
    assert "memberships" not in access.user("alice")
    assert (tmp_path / "Projects" / "NewProject" / "summary.md").is_file()


@pytest.mark.parametrize("metadata", [{}, {"schema_version": 0}, {"schema_version": 999},
                                      {"schema_version": None}, {"schema_version": True},
                                      {"schema_version": "arbitrary"}, {"schema_version": 1}])
def test_project_registry_consumes_fields_and_keeps_declared_version(metadata) -> None:
    """Format labels do not control reads, writes, rollback or CAS."""
    from management_portal.workbench.integration.resource_index_registries import ProjectRegistryAdapter

    record = {"id": "Kept", "status": "active", "directory": {"owner_id": "Kept"}}
    raw = {**metadata, "projects": [record],
           "status_vocab": ["active", "paused"], "tag_vocab": []}
    stored = {key: value for key, value in raw.items() if key != "tag_vocab"}
    put_registry_document(project_registry.COLLECTION, project_registry.DOCUMENT_ID, stored)
    store = project_registry.get_registry_store()
    before_revision = project_registry.revision()
    assert project_registry.projects_readonly() == raw["projects"]
    assert project_registry.revision() == before_revision
    assert project.load_projects_payload() == raw
    assert store.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) == stored
    assert project_registry.knowledge_tags_configuration()["tags"] == []
    assert project_registry.revision() == before_revision
    records, state = ProjectRegistryAdapter().scan()
    assert [record["resource_id"] for record in records] == ["Kept"]
    assert state["project_ids"] == ["Kept"] and state["resource_errors"] == []
    assert {key: state[key] for key in metadata} == metadata
    assert ("schema_version" in state) == ("schema_version" in raw)
    with project_registry.mutate():
        pass
    assert store.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) == stored
    assert project_registry.revision() == before_revision

    with pytest.raises(project_registry.TagsChanged):
        project_registry.replace_tags([], expected_version="stale")
    with pytest.raises(RuntimeError, match="abort"):
        with project_registry.mutate() as document:
            document["projects"][0]["status"] = "paused"
            raise RuntimeError("abort")
    assert store.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) == stored
    assert project_registry.revision() == before_revision

    with project_registry.mutate() as document:
        document["projects"][0]["status"] = "paused"
    expected = {**stored, "projects": [{**record, "status": "paused"}]}
    assert store.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) == expected
    assert project_registry.revision() > before_revision


@pytest.mark.parametrize("document, message", [
    ([], "must be an object"),
    ({}, "projects must be an array"),
    ({"schema_version": 1}, "projects must be an array"),
    ({"schema_version": 1, "projects": {}}, "projects must be an array"),
    ({"schema_version": 1, "projects": [None]}, "entries must be objects"),
    ({"schema_version": 1, "projects": [], "status_vocab": "active"}, "status_vocab must be an array"),
    ({"schema_version": 1, "projects": [], "tag_vocab": None}, "tag_vocab must be an array"),
])
def test_project_registry_rejects_unreadable_fields(document, message):
    with pytest.raises(RuntimeError, match=message):
        project_registry._normalized(document)


def test_project_registry_bad_projects_are_not_read_or_overwritten_as_empty():
    raw = {"schema_version": 1, "projects": {}}
    # Reproduce already-persisted damaged storage, before current notification triggers.
    store = project_registry.get_registry_store()
    with store.database.transaction() as conn:
        conn.execute("ALTER TABLE project_registration_records DISABLE TRIGGER project_registration_changed")
        with store.writer(project_registry.COLLECTION, connection=conn) as writer:
            writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, raw)
        conn.execute("ALTER TABLE project_registration_records ENABLE TRIGGER project_registration_changed")
    revision = project_registry.revision()
    with pytest.raises(RuntimeError, match="projects must be an array"):
        project.load_projects_payload()
    with pytest.raises(RuntimeError, match="projects must be an array"):
        with project_registry.mutate():
            pytest.fail("malformed registry must not be exposed for writing")
    assert project_registry.get_registry_store().get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) == raw
    assert project_registry.revision() == revision


def test_user_project_creation_does_not_write_project_roles(monkeypatch):
    """用户创建项目不写入项目角色"""
    access = FakeAccessStore()
    monkeypatch.setattr(project, 'create_project', lambda payload, **_context: {'resource_id': payload['id']})
    result = project.register_project({'id': 'NewProject'}, actor='alice', access_store=access)
    assert result == {'resource_id': 'NewProject'}
    assert access.updates == []


@pytest.mark.parametrize('status', ['active', 'disabled', 'archived', 'missing'])
def test_user_project_creation_requires_a_registered_active_creator(monkeypatch, status):
    """项目创建只接受已登记且有效的 User

    校验普通 User 的 Project 创建入口、默认授权及创建者管理权。

    :design: decision_4648f7fa3295, decision_b820faf42218
    """
    access = FakeAccessStore()
    if status == 'missing':
        access.users.clear()
    else:
        access.users['alice']['status'] = status
    calls = []
    monkeypatch.setattr(project, 'create_project', lambda *args, **kwargs: calls.append(args) or {'resource_id': 'NewProject'})
    if status == 'active':
        result = project.register_project({'id': 'NewProject'}, actor='alice', access_store=access)
        assert 'initial_admin_ids' not in result
        assert access.updates == []
    else:
        with pytest.raises(PermissionError, match='active Portal user'):
            project.register_project({'id': 'NewProject'}, actor='alice', access_store=access)
        assert calls == access.updates == []


def test_a_project_id_may_use_chinese_letters(monkeypatch, tmp_path):
    """项目标识支持中文且拒绝空格与路径穿越"""
    # sample_admin 10-13: AI员工 keeps its name, and the ID rule takes Chinese letters.
    from management_portal.resources import project_registry

    write_projects("schema_version: 1\nprojects: []\n")
    monkeypatch.setattr(project, "PROJECTS_ROOT", tmp_path / "Projects")
    assert project.create_project({"id": "AI员工", "project_type": "company"})["resource_id"] == "AI员工"
    assert (tmp_path / "Projects" / "AI员工" / "summary.md").is_file()
    assert project_registry.clean_new_project_id("机器人公司") == "机器人公司"
    for bad in ("bad id", "../x", "a/b", "x" * 81):
        with pytest.raises(ValueError):
            project_registry.clean_new_project_id(bad)


@pytest.mark.parametrize("name", ["pvt_0123456789ab", " article_abcdef012345 ", "future_type_000000000000"])
def test_project_names_reserve_unified_ids_before_creating_directories(name, monkeypatch, tmp_path):
    """项目名称避开统一资源 ID 格式，包括尚未登记的类型。"""
    import re

    projects = tmp_path / "Projects"
    monkeypatch.setattr(project, "PROJECTS_ROOT", projects)
    assert not re.fullmatch(project.REGISTER_CONTRACT["properties"]["id"]["pattern"], name)
    with pytest.raises(ValueError, match="实际项目名"):
        project.create_project({"id": name, "project_type": "personal"})
    assert not projects.exists()


def test_a_project_commits_with_its_creator_and_its_place_in_the_permission_trees(monkeypatch, tmp_path):
    """项目登记记录写入创建者，并与它在权限树中的位置同一事务提交

    创建者写进 Project 自己的记录（created_by），权限系统开启时 Project 在登记的事务里放进 R 树并得到“Project 创建人”表项；
    放置失败时登记一起回滚，目录由持久 intent 保留，原操作可恢复。
    """
    from management_portal.permission_system import par
    from tests.support.permission_test_support import enable, user_fact

    write_projects("schema_version: 1\nprojects: []\n")
    monkeypatch.setattr(project, "PROJECTS_ROOT", tmp_path / "Projects")
    permissions = enable(monkeypatch)
    permissions.users("alice", category="intern")
    project.create_project({"id": "Made"}, actor="alice")
    assert project_registry.project("Made")["created_by"] == "alice"
    assert permissions.store.paths("R", ["Made"])["Made"][-2:] == ["@projects", "Made"]
    assert permissions.holds("alice", "@full", "Made")

    def fails(*_args, **_kwargs):
        raise RuntimeError("placing failed")
    with monkeypatch.context() as patch:
        patch.setattr(par.PARPermissions, "register_project_permissions", fails)
        with pytest.raises(RuntimeError, match="placing failed"):
            project.create_project({"id": "Lost"}, actor="alice", operation_id='lost-project')
    assert project_registry.project("Lost") is None
    assert (tmp_path / "Projects" / "Lost").is_dir()
    project.create_project({"id": "Lost"}, actor="alice", operation_id='lost-project')
    assert project_registry.project('Lost')['created_by'] == 'alice'


def test_project_lookup_does_not_copy_siblings_or_retain_old_fields(monkeypatch):
    from types import SimpleNamespace
    import copy

    items = [{"id": str(i), "directory": {"owner_id": str(i)}, "tags": ["original"]} for i in range(32)]
    project_registry.replace({"projects": items})
    assert project_registry.project("missing") is None
    copies = []
    def clone(item):
        copies.append(item)
        return copy.deepcopy(item)
    with monkeypatch.context() as scope:
        scope.setattr(project_registry, "copy", SimpleNamespace(deepcopy=clone))
        def no_registry_load(*args):
            raise AssertionError("a point read must not fetch the registry and tag vocabulary")
        scope.setattr(project_registry, "_read_project_registry", no_registry_load)
        from management_common import location_records
        located = []
        original = location_records.located_record
        def track(item):
            located.append(item)
            return original(item)
        scope.setattr(location_records, "located_record", track)
        target = project_registry.project(" 31 ")
        assert located == [items[-1]]
        assert copies == [items[-1]]
    target["tags"].clear()
    assert project_registry.project("31") == items[-1]
    project_registry.replace({"projects": items[:-1]})
    assert project_registry.project("31") is None


def test_a_project_is_named_only_by_its_id():
    """项目仅以标识命名并拒绝额外名称字段"""
    # AI员工 once also showed as AlignMe: its record carried a display name that
    # titled it and found it.  The ID is a Project's only name.
    from management_portal.workbench.integration import resource_index_registries

    record = {"id": "AI员工", "status": "active", "directory": {"owner_id": "AI员工"}}
    write_projects({"projects": [record]})
    with pytest.raises(KeyError):
        project._project_record("AlignMe")
    indexed = resource_index_registries.ProjectRegistryAdapter().project_record("project", project_registry.project("AI员工"))
    assert indexed["title"] == "AI员工" and "name" not in indexed["attributes"]
    with pytest.raises(ValueError, match="AI员工.name"):
        with project_registry.mutate() as document:
            document["projects"][0]["name"] = "AlignMe"
    with pytest.raises(ValueError, match="RobotWorker.name"):
        write_projects({"projects": [{"id": "RobotWorker", "name": "Robots"}]})
    assert project_registry.project("AI员工") == record


def test_a_project_record_holds_only_the_fields_portal_reads():
    """项目注册记录仅保留 Portal 使用的字段"""
    # FlowTango and DRAM Stacking carried a legacy db_name that nothing read: a
    # copy nobody keeps current, like the display name.
    record = {"id": "FlowTango", "status": "active", "directory": {"owner_id": "FlowTango"}}
    write_projects({"projects": [record]})
    with pytest.raises(ValueError, match="FlowTango.db_name"):
        with project_registry.mutate() as document:
            document["projects"][0]["db_name"] = "flowtango_db"
    with project_registry.mutate() as document:
        document["projects"].append({"id": "Full", **{field: "" for field in project_registry.PROJECT_FIELDS - {"id", "directory"}},
                                     'directory': {'owner_id': 'Full'}})
    assert project_registry.project("FlowTango") == record
    # An invalid persisted record is also rejected when read through the owner.
    put_registry_document(project_registry.COLLECTION, project_registry.DOCUMENT_ID, {
        "schema_version": 1, "projects": [{**record, "db_name": "flowtango_db"}]})
    with pytest.raises(ValueError, match="FlowTango.db_name"):
        project_registry.projects_readonly()


@pytest.mark.parametrize("language, heading, placeholder", [
    ("zh-CN", "项目目标", "[待补充]"),
    ("en", "Project goals", "[To be completed]"),
])
def test_project_summary_seed_uses_current_layout_and_preserves_edits(
    monkeypatch, tmp_path, language, heading, placeholder,
):
    """新建摘要使用当前目录布局；幂等创建不覆盖人工编辑。

    :module: workflow.project
    :design: decision_4648f7fa3295
    """
    write_projects({"projects": [], "status_vocab": ["active"], "tag_vocab": [
        {"id": name, "folder": name, "description": name} for name in ("plan", "review", "todo")
    ]})
    monkeypatch.setattr(project, "PROJECTS_ROOT", tmp_path / "Projects")
    payload = {"id": "摘要项目", "project_type": "company", "language": language}
    project.create_project(payload, actor="alice", operation_id="summary-seed")
    root = tmp_path / "Projects" / "摘要项目"
    summary = project.project_summary("摘要项目")
    assert summary["exists"] and summary["text"].startswith("# 摘要项目\n")
    assert heading in summary["text"] and placeholder in summary["text"]
    assert {p.name for p in root.iterdir()} == {"summary.md", "workspace", "agents", "knowledge_base"}
    for directory in ("workspace", "agents", "knowledge_base"):
        assert f"`{directory}/`" in summary["text"] and (root / directory).is_dir()
    assert {p.name for p in (root / "knowledge_base").iterdir()} == {"plan"}
    assert (root / "workspace" / "README.md").is_file()
    assert (root / "workspace" / "HDD").is_dir()
    assert "language" not in project_registry.project("摘要项目")
    project.save_project_summary("摘要项目", "# Maintainer text\n")
    project.create_project(payload, actor="alice", operation_id="summary-seed")
    assert project.project_summary("摘要项目")["text"] == "# Maintainer text\n"


def test_project_summary_seed_failure_does_not_register_and_same_operation_recovers(monkeypatch, tmp_path):
    """摘要写失败不登记半成品，原创建操作可恢复。

    :module: workflow.project
    :design: decision_4648f7fa3295
    """
    write_projects({"projects": [], "status_vocab": ["active"]})
    monkeypatch.setattr(project, "PROJECTS_ROOT", tmp_path / "Projects")
    payload = {"id": "SeedRetry", "description": "保留 /原始/路径 与 project ID"}
    original = Path.write_text
    def fail_summary(path, *args, **kwargs):
        if path.name == "summary.md":
            raise OSError("summary storage unavailable")
        return original(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", fail_summary)
        with pytest.raises(OSError, match="summary storage unavailable"):
            project.create_project(payload, actor="alice", operation_id="seed-retry")
    assert project_registry.project("SeedRetry") is None
    project.create_project(payload, actor="alice", operation_id="seed-retry")
    assert payload["description"] in project.project_summary("SeedRetry")["text"]
    assert project_registry.project("SeedRetry")["created_by"] == "alice"
