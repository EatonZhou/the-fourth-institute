"""RenameProject: a Project's ID and directory change together (decision_6591e7793116).

:importance: P1
:design: decision_6591e7793116


:module: workflow.project

:feature: paper
"""
from __future__ import annotations

from tests.support.repo_case import repo_case_path  # noqa: F401 - disposable tmp_path
from tests.support.permission_test_support import permissions  # noqa: F401 - fixture dependencies

from tests.support.project_rename_test_support import _Residents, _git, world
import json
import os
import subprocess
from pathlib import Path

import pytest

from management_common.portal.database import portal_database
from management_portal.resources import project_registry, project_rename; from management_portal.execution.providers import provider_session_relocation
from management_portal.hatg import catalog
from management_portal.resources.project_rename import ProjectRename, RenameBlocked, Rewriter
from management_portal.resources import isa as resource_isa
from management_portal.society_service.project_domain import ProjectExecutionControl
from tests.support.registry_support import write_projects

@pytest.fixture
def project_change(tmp_path):
    projects = tmp_path / "Projects"
    return ProjectRename("ACLink", "ACLinkNext", projects / "ACLink", projects / "ACLinkNext", projects_root=projects)


@pytest.mark.parametrize(("before", "after"), [
    ("{projects}/ACLink", "{projects}/ACLinkNext"),
    ("cd {projects}/ACLink/src && make", "cd {projects}/ACLinkNext/src && make"),
    ("见 `{projects}/ACLink`。", "见 `{projects}/ACLinkNext`。"),
    ("目录 {projects}/ACLink.", "目录 {projects}/ACLinkNext."),
    ("/Projects/ACLink", "/Projects/ACLinkNext"),
    ("projects:ACLink", "projects:ACLinkNext"),
    ("projects:ACLink/agents/lineage_a/residents/resident_b/workspace", "projects:ACLinkNext/agents/lineage_a/residents/resident_b/workspace"),
    ("projects:ACLink-Co-Kernel/x", "projects:ACLink-Co-Kernel/x"),
    ("projects:ACLink.md", "projects:ACLink.md"),
    ("features:projects:ACLink/x", "features:projects:ACLink/x"),
    ("{projects_uri}/ACLink/a.pdf", "{projects_uri}/ACLinkNext/a.pdf"),
    # Other directories that start the same way, or contain the path.
    ("{projects}/ACLink-Co-Kernel/x", "{projects}/ACLink-Co-Kernel/x"),
    ("{projects}/ACLinkCoKernel", "{projects}/ACLinkCoKernel"),
    ("{projects}/ACLink.md", "{projects}/ACLink.md"),
    ("{outside}{projects}/ACLink/x", "{outside}{projects}/ACLink/x"),
    ("{outside}/home/Projects/ACLink", "{outside}/home/Projects/ACLink"),
])
def test_paths_change_only_under_the_old_directory(before, after, project_change):
    """Project 改名只改写旧目录下的路径

    旧目录的绝对路径与共享根相对路径改到新目录；名字以旧目录开头的其他目录、包含该路径的更长路径保持不变。
    """
    projects = project_change.projects_root
    roots = {"projects": projects.as_posix(), "projects_uri": projects.as_uri(),
             "outside": (projects.parent / "unrelated").as_posix()}
    assert Rewriter(project_change).value(before.format(**roots)) == after.format(**roots)


def test_only_owner_declared_json_fields_are_project_references(project_change):
    from management_portal.features.article.record_storage import OWNER
    doc = {"project_ids": ["ACLink", "ACLinkCoKernel"], "title": "ACLink",
           "memberships": {"ACLink": "admin"}, "config": {"project_id": "ACLink"},
           "binding_id": "portal-chat:sample_admin:project:project:ACLink"}
    after = OWNER["rename_project"]["article"](doc, project_change.old_id, project_change.new_id)
    assert after == {**doc, "project_ids": ["ACLinkNext", "ACLinkCoKernel"]}
    assert set(OWNER["rename_project"]) == {"article"}


def test_rename_is_a_declared_resource_instruction():
    """RenameProject 由 ResourceService 执行并登记处理函数

    RenameProject 由 ResourceService 执行、会改变状态，并登记了处理函数。

    :design: decision_b820faf42218
    """
    declaration = catalog.instruction_catalog()["RenameProject"]
    assert declaration.owner == "resource" and declaration.mutates
    assert resource_isa.HANDLERS["RenameProject"] is resource_isa.rename_project


# -- the whole rename against the test database --------------------------------------








def _permission_nodes(world):
    """``{id: path}`` of the R elements the fixture placed, under either Project ID."""
    return world["permissions"].store.paths("R", ["Old", "New", "Taken", "article_aaaaaaaaaaaa"])


def _probe_rows(world, table):
    with portal_database(schema="rename_probe").snapshot() as connection:
        return [tuple(row) for row in connection.execute(
            f'SELECT * FROM "{world["probe"]}".{table} ORDER BY 1').fetchall()]


def test_rename_updates_area_references_even_when_the_registered_file_is_missing(world):
    database = portal_database(schema="rename_probe")
    probe = world["probe"]
    with database.transaction() as connection:
        connection.execute(f'CREATE TABLE "{probe}".locations (id TEXT PRIMARY KEY, path TEXT, config JSONB)')
        connection.execute(f'INSERT INTO "{probe}".locations VALUES (%s,%s,%s::jsonb)', (
            "workspace_stable", "projects:Old/missing", json.dumps({"repo": "projects:Old/src"})))
        connection.execute(f'INSERT INTO "{probe}".instruction_executions VALUES (%s,%s)',
                           ("area-history", "projects:Old/missing"))
    project_rename.rename_project("Old", "New", "alice", execution_control=_Residents())
    assert _probe_rows(world, "locations") == [
        ("workspace_stable", "projects:Old/missing", {"repo": "projects:Old/src"})]
    assert ("area-history", "projects:Old/missing") in _probe_rows(world, "instruction_executions")


def test_a_rename_moves_the_directory_and_every_reference_follows(world, monkeypatch, tmp_path):
    """Project 改名移动目录且所有引用跟随

    改名后目录、正式登记、权限树和授权跟随；临时 schema、自由正文、历史和未登记符号链接保持原值，登记版本前进。
    """
    residents = _Residents()
    old_root, new_root, projects = world["old_root"], world["new_root"], world["projects"]
    # A worktree in the Project of a repository outside it.
    repository = tmp_path / "repository"
    repository.mkdir()
    _git("init", "-q", cwd=repository)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=repository)
    _git("worktree", "add", "-q", str(old_root / "wt"), cwd=repository)
    history_tables = ("executions", "execution_token_usage_events", "execution_account_usage_hourly")
    with portal_database(schema="rename_probe").transaction() as connection:
        for table in history_tables:
            connection.execute(f'CREATE TABLE "{world["probe"]}".{table} (id TEXT, payload TEXT)')
            connection.execute(f'INSERT INTO "{world["probe"]}".{table} VALUES (%s,%s)',
                               ("e1", f"Old {old_root}"))
    result = project_rename.rename_project("Old", "New", "alice", execution_control=residents)

    assert (result["project_id"], result["previous_project_id"]) == ("New", "Old")
    assert not old_root.exists() and (new_root / "summary.md").is_file()
    # The registry: the new ID at the new path, the other Project untouched.
    assert [(item["id"], item["path"]) for item in project_registry.projects()] == [
        ("New", str(new_root)), ("Taken", str(projects / "Taken"))]
    # Database records; history keeps what it said.
    items = {row[0]: row for row in _probe_rows(world, "items")}
    assert set(items) == {"Old", "OldX"}
    assert items["Old"][1] == "Old"
    doc = json.loads(items["Old"][2])
    assert doc == {"memberships": {"Old": "admin"}, "path": f"{old_root}/agents/r1", "other": f"{projects}/OldX"}
    assert "\\u" not in items["Old"][2] or items["Old"][2].isascii()
    assert items["Old"][3] == {"project_ids": ["Old"], "binding": "portal-chat:u:project:project:Old"}
    assert items["OldX"][3] == {"project_ids": ["OldX"]}
    assert _probe_rows(world, "instruction_executions") == [("i1", f"Old {old_root}")]
    assert _probe_rows(world, "project_links") == [("alice", "Old")]
    assert not any(name.startswith("rename_probe.") for name in result["database"]["tables"])
    for table in history_tables:
        assert _probe_rows(world, table) == [("e1", f"Old {old_root}")]
        assert f"execution_runtime.{table}" not in result["database"]["tables"]
    # Permissions: the Project's element and the paths under it carry the new ID; entries follow.
    nodes = _permission_nodes(world)
    assert set(nodes) == {"New", "Taken", "article_aaaaaaaaaaaa"}
    assert nodes["New"][-1] == "New" and nodes["article_aaaaaaaaaaaa"][-2:] == ["New", "article_aaaaaaaaaaaa"]
    # The Project's P and R elements and the article under it.
    assert result["database"]["tables"]["permission.scheme_nodes.path"] == 3
    permissions = world["permissions"]
    assert permissions.holds("alice", "@admin", "New")
    assert permissions.holds("alice", "@admin", "article_aaaaaaaaaaaa")
    assert permissions.holds("alice", "@viewer", "Taken") and not permissions.holds("alice", "@contributor", "Taken")
    # Files in the Project, the worktree link outside it and symlinks into it.
    assert (new_root / "summary.md").read_text(encoding="utf-8") == "# Old\n\n目标\n"
    assert (new_root / "agent_port/boot.md").read_text(encoding="utf-8") == "# Old 项目指南\n"
    assert (new_root / "notes.md").read_text(encoding="utf-8") == (
        f"代码在 {old_root}/src，另见 {projects}/OldX 与 #project(\"Old\")。\n")
    assert subprocess.run(["git", "status", "--short"], cwd=new_root / "wt", capture_output=True).returncode == 0
    assert subprocess.run(["git", "worktree", "list"], cwd=repository, capture_output=True,
                          text=True).stdout.count(str(new_root / "wt")) == 1
    assert os.readlink(world["agents"] / "notes") == str(old_root / "notes.md")
    # Provider state kept per working directory.
    assert f'[projects."{world["old_root"]}/src"]' in (world["home"] / ".codex/config.toml").read_text()
    assert (world["accounts"] / "codex/codex_one/config.toml").read_text().count(f'[projects."{new_root}/wt"]') == 1
    claude = world["accounts"] / "claude/claude_one/projects"
    assert (claude / provider_session_relocation.claude_project_key(str(new_root)) / "memory").is_dir()
    assert json.loads((world["kimi"] / "workspaces.json").read_text())["workspaces"]["w"]["root"] == str(new_root)
    assert result["files"].get("errors") is None
    # Papers outside the Project follow the new ID (DRAM Stacking's kept the old one).
    relations = world["paper_manifest"]()["relations"]["projects"]
    assert [item["project_id"] for item in relations] == ["New", "OldX"]
    # Every feature with Project relations reports; this Project has no research map directions.
    assert result["relations"] == {"paper": ["paper_aaaaaaaaaaaa"], "projects": []}
    assert result["external_references"] == [str(project_rename.SERVICE_SCRIPT_ROOTS[0] / "job.py")]
    assert residents.calls == []  # Execution control belongs to the shared directory owner.


def test_a_dry_run_reports_and_changes_nothing(world):
    """Project 改名预演只报告不修改

    dry_run 返回将改写的数据库行、权限树路径与文件，目录、登记、数据库与权限树保持不变。

    :importance: P2
    """
    result = project_rename.rename_project("Old", "New", "alice", dry_run=True, execution_control=_Residents())
    assert result["dry_run"] and result["blockers"] == [] and result["busy_resident_ids"] == []
    assert result["database"]["tables"]["resource_registry.project_registration_records"] == 1
    assert result["database"]["tables"]["permission.scheme_nodes.path"] == 3
    assert set(_permission_nodes(world)) == {"Old", "Taken", "article_aaaaaaaaaaaa"}
    assert result['files']['rewritten'] == []
    # Every feature with Project relations reports; this Project has no research map directions.
    assert result["relations"] == {"paper": ["paper_aaaaaaaaaaaa"], "projects": []}
    relations = world["paper_manifest"]()["relations"]["projects"]
    assert [item["project_id"] for item in relations] == ["Old", "OldX"]
    assert world["old_root"].is_dir() and not world["new_root"].exists()
    assert [item["id"] for item in project_registry.projects()] == ["Old", "Taken"]
    assert {row[0] for row in _probe_rows(world, "items")} == {"Old", "OldX"}


def test_dry_run_reports_reserved_descendant_and_destination(world):
    """改名预演报告源目录下及目标目录的占用，不释放原预留。"""
    from management_common.directory.cleanup_store import DirectoryCleanupStore

    queue = DirectoryCleanupStore()
    with queue.database.transaction() as connection:
        queue.reserve(world["old_root"] / "pending", operation_id="creating", purpose="create", connection=connection)
        queue.reserve(world["new_root"], operation_id="moving", purpose="move", connection=connection)
    result = project_rename.rename_project("Old", "New", "alice", dry_run=True, execution_control=_Residents())
    assert [(item["kind"], item["path"]) for item in result["blockers"]] == [
        ("directory_reservation", str(world["old_root"])),
        ("directory_reservation", str(world["new_root"])),
    ]
    assert "creating" in result["blockers"][0]["reason"]
    with queue.database.snapshot() as connection:
        with pytest.raises(FileExistsError, match="moving"):
            queue.check_available(world["new_root"], connection=connection)


def test_same_filesystem_rename_does_not_wait_for_running_resident(world, monkeypatch):
    """同文件系统改名先就绪文件，提交登记后恢复接单。"""
    monkeypatch.setattr(ProjectExecutionControl, "affected_residents", lambda *_args: ["resident_aaaaaaaaaaaa"])
    residents = _Residents(busy=["resident_aaaaaaaaaaaa"])
    project_rename.rename_project("Old", "New", "alice", execution_control=residents)
    assert residents.calls == []
    assert not world["old_root"].exists() and world["new_root"].is_dir()


def test_a_failed_database_rewrite_moves_the_directory_back(world, monkeypatch):
    """数据库改写失败时 Project 目录移回原处

    目录移动后数据库事务失败时目录移回原处、接单恢复、登记不变。
    """
    residents = _Residents()

    def fail(*_args, **kwargs):
        if kwargs.get("apply"):
            assert world["new_root"].is_dir()
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(project_rename, "rewrite_database", fail)
    with pytest.raises(RuntimeError):
        project_rename.rename_project("Old", "New", "alice", execution_control=residents)
    assert world["old_root"].is_dir() and not world["new_root"].exists()
    assert residents.calls == []
    assert [item["id"] for item in project_registry.projects()] == ["Old", "Taken"]


def test_mounts_and_services_outside_portal_block_the_rename(world, monkeypatch):
    """Portal 之外的挂载和服务阻止 Project 改名

    项目目录中有挂载点或 systemd 服务配置使用该目录时拒绝改名，预演列出阻止项；只引用其他目录的服务不算。
    """
    unit = world["units"] / "lab.service"
    unit.write_text(f"[Service]\nWorkingDirectory={world['old_root']}/src/backend\n")
    (world["units"] / "other.service").write_text(f"[Service]\nWorkingDirectory={world['projects']}/OldX\n")
    mountinfo = project_rename.MOUNTINFO
    mountinfo.write_text(f"36 35 8:1 /x {str(world['old_root']).replace(' ', chr(92) + '040')}/data rw - ext4 /dev/sda rw\n")
    preview = project_rename.rename_project("Old", "New", "alice", dry_run=True, execution_control=_Residents())
    assert preview["blockers"] == [{"kind": "mount", "path": f"{world['old_root']}/data"},
                                   {"kind": "systemd_unit", "path": str(unit)}]
    residents = _Residents()
    with pytest.raises(RenameBlocked):
        project_rename.rename_project("Old", "New", "alice", execution_control=residents)
    assert residents.calls == [] and world["old_root"].is_dir()


@pytest.mark.parametrize(("new_id", "error"), [
    ("Taken", RenameBlocked), ("bad id", ValueError), ("../x", ValueError), ("Old", ValueError),
    ("pvt_0123456789ab", ValueError), ("workspace_123456789abc", ValueError),
])
def test_invalid_targets_change_nothing(world, new_id, error):
    """无效的新 Project ID 不改变任何内容

    新 ID 已被使用、不符合 ID 规则或与现在相同时拒绝，目录不动。

    :importance: P2
    """
    with pytest.raises(error):
        project_rename.rename_project("Old", new_id, "alice", execution_control=_Residents())
    assert world["old_root"].is_dir()


def test_an_existing_target_directory_blocks_the_rename(world):
    """目标目录已存在时拒绝 Project 改名

    项目根目录中的 <新 ID> 已存在时拒绝改名，不覆盖已有内容。

    :importance: P2
    """
    world["new_root"].mkdir()
    with pytest.raises(RenameBlocked):
        project_rename.rename_project("Old", "New", "alice", execution_control=_Residents())


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("status_vocab,tag_vocab", [
    (["Old"], []),
    ([], [{"id": "archive", "folder": "Old", "description": "archive"}]),
])
def test_a_project_id_that_is_also_a_status_cannot_be_renamed_by_id(world, dry_run, status_vocab, tag_vocab):
    """与 Project 状态或知识标签同名的 ID 不能按 ID 改名。

    :importance: P2
    """
    write_projects({"schema_version": 1, "status_vocab": status_vocab, "tag_vocab": tag_vocab, "projects": [
        {"id": "Old", "path": str(world["old_root"]), "directory": {"owner_id": "Old"}}]})
    project_registry.clear_cache()
    before = project_registry.load()
    with pytest.raises(RenameBlocked, match="同时是 Project 状态或知识标签"):
        project_rename.rename_project("Old", "New", "alice", dry_run=dry_run, execution_control=_Residents())
    assert project_registry.load() == before
    assert world["old_root"].is_dir()
    assert not world["new_root"].exists()
