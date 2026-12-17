"""Shared test fixtures for project rename."""

from __future__ import annotations
import json
import os
import subprocess
import pytest
from management_common.portal.database import _database_schema, portal_database
from management_portal.resources import project_registry, project_rename; from management_portal.execution.providers import provider_session_relocation
from management_portal.society_service.project_domain import ProjectExecutionControl
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.registry_support import write_projects


class _Residents(ProjectExecutionControl):
    def __init__(self, busy=()):
        super().__init__('alice')
        self.busy_ids = list(busy)
        self.calls = []

    def busy(self, ids):
        self.calls.append(('busy', list(ids)))
        return [item for item in ids if item in self.busy_ids]


def _git(*arguments, cwd):
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"})


@pytest.fixture
def world(monkeypatch, tmp_path, permissions):
    projects = tmp_path / "Projects"
    old_root = projects / "Old"
    (old_root / "agent_port").mkdir(parents=True)
    (old_root / "summary.md").write_text("# Old\n\n目标\n", encoding="utf-8")
    (old_root / "agent_port/boot.md").write_text("# Old 项目指南\n", encoding="utf-8")
    (old_root / "notes.md").write_text(
        f"代码在 {old_root}/src，另见 {projects}/OldX 与 #project(\"Old\")。\n", encoding="utf-8")
    (projects / "OldX").mkdir()
    # A worktree in the Project of a repository outside it.
    repository = tmp_path / "repository"
    repository.mkdir()
    _git("init", "-q", cwd=repository)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=repository)
    _git("worktree", "add", "-q", str(old_root / "wt"), cwd=repository)
    agents = tmp_path / "Agents"
    agents.mkdir()
    (agents / "notes").symlink_to(old_root / "notes.md")
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex/config.toml").write_text(f'[projects."{old_root}/src"]\ntrust_level = "trusted"\n')
    # Only explicitly registered Provider directories participate in project moves.
    accounts = tmp_path / "accounts"
    codex_account = accounts / "codex/codex_one"
    codex_account.mkdir(parents=True)
    (codex_account / "config.toml").write_text(f'[projects."{old_root}/wt"]\ntrust_level = "trusted"\n')
    claude = accounts / "claude/claude_one/projects"
    (claude / provider_session_relocation.claude_project_key(str(old_root)) / "memory").mkdir(parents=True)
    from management_portal.execution.accounts.registrations import update_registration, registration
    for account_id, path in (("codex_one", codex_account), ("claude_one", claude.parent)):
        row = registration(account_id)
        update_registration(account_id, {"config": {**row["config"], "account_dir": str(path)}}, row["version"], "test")
    kimi = tmp_path / "kimi"
    kimi.mkdir()
    (kimi / "workspaces.json").write_text(json.dumps({"workspaces": {"w": {"root": str(old_root)}}}))
    services = tmp_path / "Services"
    services.mkdir()
    (services / "job.py").write_text(f'ROOT = "{old_root}"\n')
    # A paper in the shared library, outside the Project, related to it and to another Project.
    from management_portal.features.paper import store as paper_store

    library = paper_store.PaperStore(tmp_path / "Papers")
    monkeypatch.setattr(paper_store, "PAPER_STORE", library)
    paper = library.root / "items/2026/paper-one"
    paper.mkdir(parents=True)
    paper_store.metadata.save_manifest(library.root, paper, {
        "paper_id": "paper_aaaaaaaaaaaa",
        "relations": {"projects": [
            {"project_id": "Old", "relation": "relevant"},
            {"project_id": "OldX", "relation": "relevant"},
        ]},
    }, create=True)
    units = tmp_path / "units"
    units.mkdir()
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("")
    for name, value in {
        "PROJECTS_ROOT": projects, "HOME": home,
        "SERVICE_SCRIPT_ROOTS": (services,),
        "SYSTEMD_UNIT_DIRS": (units,), "MOUNTINFO": mountinfo,
    }.items():
        monkeypatch.setattr(project_rename, name, value)
    monkeypatch.setattr(provider_session_relocation, "kimi_home", lambda: kimi)

    write_projects({"schema_version": 1, "status_vocab": ["active"], "tag_vocab": [], "projects": [
        {"id": "Old", "path": str(old_root), "status": "active", "description": "d",
         "directory": {"owner_id": "Old"}},
        {"id": "Taken", "path": str(projects / "Taken"), "status": "active"},
    ]})
    project_registry.clear_cache()

    # Records in a Portal schema of this test database, and a history table.
    probe = _database_schema("rename_probe")
    database = portal_database(schema="rename_probe")
    with database.transaction() as connection:
        connection.execute(f'DROP SCHEMA IF EXISTS "{probe}" CASCADE')
        connection.execute(f'CREATE SCHEMA "{probe}"')
        connection.execute(f'CREATE TABLE "{probe}".items (id TEXT PRIMARY KEY, title TEXT, doc TEXT, data JSONB)')
        connection.execute(f'CREATE TABLE "{probe}".instruction_executions (id TEXT, payload TEXT)')
        connection.execute(f'CREATE TABLE "{probe}".project_links (actor TEXT PRIMARY KEY, project_id TEXT NOT NULL)')
        connection.execute(f'INSERT INTO "{probe}".items VALUES (%s,%s,%s,%s::jsonb)', (
            "Old", "Old", json.dumps({"memberships": {"Old": "admin"}, "path": f"{old_root}/agents/r1",
                                      "other": f"{projects}/OldX"}, ensure_ascii=True),
            json.dumps({"project_ids": ["Old"], "binding": "portal-chat:u:project:project:Old"}),
        ))
        connection.execute(f'INSERT INTO "{probe}".items VALUES (%s,%s,%s,%s::jsonb)', (
            "OldX", "OldX", json.dumps({"path": f"{projects}/OldX"}), json.dumps({"project_ids": ["OldX"]}),
        ))
        connection.execute(f'INSERT INTO "{probe}".instruction_executions VALUES (%s,%s)', ("i1", f"Old {old_root}"))
        connection.execute(f'INSERT INTO "{probe}".project_links VALUES (%s,%s)', ("alice", "Old"))

    # The Projects and an article in Old in the permission trees, and manual entries for alice on them.
    permissions.users("alice", category="intern")
    permissions.place(Fact("project", "Old"), Fact("project", "Taken"),
                      Fact("article", "article_aaaaaaaaaaaa", {"project": "Old"}))
    permissions.grant("alice", "Old", "@admin")
    permissions.grant("alice", "Taken", "@viewer")
    yield {"projects": projects, "old_root": old_root, "new_root": projects / "New", "repository": repository,
           "paper_manifest": lambda: library.read_manifest(paper),
           "agents": agents, "home": home, "accounts": accounts, "kimi": kimi, "units": units, "probe": probe,
           "permissions": permissions}
    with database.transaction() as connection:
        connection.execute(f'DROP SCHEMA IF EXISTS "{probe}" CASCADE')
    project_registry.clear_cache()
