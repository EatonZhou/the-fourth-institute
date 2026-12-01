"""
:module: platform.core
"""
from __future__ import annotations

from tests.support.unified_id_script_test_support import _script_env
from tests.support.runtime_configuration_support import BIND_CHILD_DATABASE, child_database_environment
import json
import subprocess
from management_common import host_instances
from management_common.code_environment import runtime_python
from pathlib import Path

import yaml


PORTAL_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = PORTAL_ROOT / "core_skills/tfi-unified-id/scripts/resource_id.py"

def _scan_command(*arguments):
    program = BIND_CHILD_DATABASE + (
        "from tests.support.runtime_configuration_support import configure_runtime\n"
        "configure_runtime(isa_routing='local', local_services=frozenset({'society', 'resource'}), "
        "notifications_enabled=False, watch_filesystem=False)\n"
        "import os, runpy, sys\n"
        "from pathlib import Path\n"
        "from management_common import host_instances\n"
        "host_instances.user_home = lambda: Path(os.environ['TFI_TEST_SCAN_HOST_HOME'])\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    return [str(runtime_python(PORTAL_ROOT)), "-c", program, str(SCRIPT), *arguments]


def _scan_environment():
    return {**_script_env(child_database_environment()), "TFI_TEST_SCAN_HOST_HOME": str(host_instances.user_home())}





def _write_skill(path: Path, skill_id: str = "skill_0123456789ab") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"name: {path.parent.name}\n"
        "description: Test skill.\n"
        "metadata:\n"
        f"  id: {skill_id}\n"
        "---\n\n# Test\n",
        encoding="utf-8",
    )


def _write_knowledge_skill_article(
    path: Path,
    skill_id: str = "skill_111111111111",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"kb_id: {skill_id}\n"
        "type: skill\n"
        "project: Test\n"
        "---\n\n# Test\n",
        encoding="utf-8",
    )


def _write_todo(path: Path, todo_id: str = "todo_0123456789ab") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {todo_id}\n"
        "type: todo\n"
        "project: Test\n"
        "---\n\nTask\n",
        encoding="utf-8",
    )


def _write_review(path: Path, review_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"kb_id: {review_id}\n"
        "type: review\n"
        "project: Test\n"
        "---\n\nReview\n",
        encoding="utf-8",
    )


def _make_git_checkout(path: Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(path)],
        check=True,
    )


def test_resident_scan_uses_catalogs_without_legacy_folder(monkeypatch, capsys):
    import argparse
    import runpy
    from types import SimpleNamespace
    from management_portal.society_service.lineage import catalog as lineage_catalog; from management_portal.society_service.resident import catalog as resident_catalog
    from management_portal.resources import collaboration_registry

    namespace = runpy.run_path(str(SCRIPT))
    scan = namespace["command_scan_resident"]
    scan.__globals__["DEFAULT_PORTAL_ROOT"] = PORTAL_ROOT
    resident_id = "resident_0123456789ab"
    monkeypatch.setattr(lineage_catalog, "get_catalog", lambda: SimpleNamespace(snapshot=lambda: []))
    monkeypatch.setattr(resident_catalog, "get_catalog", lambda: SimpleNamespace(snapshot=lambda: [
        {"resident_id": resident_id, "lineage_id": "lineage_abcdef012345"}
    ]))
    monkeypatch.setattr(collaboration_registry, "CollaborationDescriptorStore", lambda: SimpleNamespace(
        list=lambda kind: [{"resource_id": resident_id}] if kind == "resident" else []
    ))
    assert scan(argparse.Namespace(), {}) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["fact_store"] == "PostgreSQL SocietyService catalogs"
    assert "lineage_root" not in result
    assert result["violation_count"] == 1
    assert result["violations"][0]["kind"] == "resident_lineage_missing"
    assert f"PostgreSQL:residents/{resident_id}" in result["violations"][0].values()


def test_repo_scan_excludes_article_git_roots_contracts(tmp_path, subtests, isolated_portal_case):
    """仓库扫描排除文章目录的 git 仓库，系统扫描只接受规范的 Skill 和 Todo ID"""
    with subtests.test(contract='test_repo_scan_excludes_article_git_roots'), isolated_portal_case() as case_path:
        tmp_path = case_path
        project = tmp_path / 'Project'
        code = project / 'runtime'
        article = project / 'article'
        _make_git_checkout(code)
        _make_git_checkout(article)
        (article / 'main.tex').write_text('\\documentclass{article}\n\\title{Article storage is not a Repo resource}\n', encoding='utf-8')
        result = subprocess.run(_scan_command('scan', 'repo', str(project), '--apply'), env=_scan_environment(), text=True, capture_output=True, check=False, timeout=30)
        payload = json.loads(result.stdout)
        assert result.returncode == 0, payload
        assert payload['checkout_count'] == 1
        assert payload['created_count'] == 1
        assert payload['created'][0]['canonical_checkout'] == str(code)
    with subtests.test(contract='test_system_scan_accepts_canonical_skill_and_todo_ids'), isolated_portal_case() as case_path:
        tmp_path = case_path
        skills = tmp_path / 'skills'
        projects = tmp_path / 'projects'
        _write_skill(skills / 'test-skill' / 'SKILL.md')
        _write_knowledge_skill_article(projects / 'Test' / 'knowledge_base' / 'skill' / 'skill-article.md')
        _write_todo(projects / 'Test' / 'knowledge_base' / 'todo' / 'task.md')
        result = subprocess.run(_scan_command('scan', 'system', '--skip-index', '--skill-root', str(skills), '--projects-root', str(projects), '--paper-root', str(tmp_path / 'papers')), env=_scan_environment(), text=True, capture_output=True, check=False, timeout=30)
        payload = json.loads(result.stdout)
        assert result.returncode == 0
        assert payload['state'] == 'clean'
        assert payload['skill_documents_scanned'] == 1
        assert payload['todo_documents_scanned'] == 1
    with subtests.test(contract='test_system_scan_rejects_missing_or_noncanonical_ids'), isolated_portal_case() as case_path:
        tmp_path = case_path
        skills = tmp_path / 'skills'
        projects = tmp_path / 'projects'
        _write_skill(skills / 'test-skill' / 'SKILL.md', 'test-skill')
        _write_todo(projects / 'Test' / 'knowledge_base' / 'todo' / 'task.md', 'todo_NOT_CANONICAL')
        result = subprocess.run(_scan_command('scan', 'system', '--skip-index', '--skill-root', str(skills), '--projects-root', str(projects), '--paper-root', str(tmp_path / 'papers')), env=_scan_environment(), text=True, capture_output=True, check=False, timeout=30)
        payload = json.loads(result.stdout)
        assert result.returncode == 2
        assert payload['state'] == 'violations'
        assert {item['kind'] for item in payload['violations']} == {'invalid_skill_id', 'invalid_todo_id'}




def test_review_scan_replaces_active_and_archived_legacy_ids(tmp_path: Path) -> None:
    """评审扫描把活动和归档评审的旧 ID 换成规范 ID，重复运行不再修改"""
    projects = tmp_path / "projects"
    papers = tmp_path / "papers"
    active = projects / "Test" / "knowledge_base" / "review" / "active.md"
    archived = (
        projects
        / "Test"
        / "knowledge_base"
        / "review"
        / ".archive"
        / "archived.md"
    )
    _write_review(active, "review_legacy_active")
    _write_review(archived, "review-legacy-archived")
    command = _scan_command(
        "scan",
        "review",
        "--projects-root",
        str(projects),
        "--paper-root",
        str(papers),
    )

    dry_run = subprocess.run(
        command,
        env=_scan_environment(),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    dry_payload = json.loads(dry_run.stdout)
    assert dry_run.returncode == 0
    assert dry_payload["review_count"] == 2
    assert dry_payload["active_count"] == 1
    assert dry_payload["archived_count"] == 1
    assert dry_payload["changed_count"] == 2

    applied = subprocess.run(
        [*command, "--apply"],
        env=_scan_environment(),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    applied_payload = json.loads(applied.stdout)
    assert applied.returncode == 0
    assert applied_payload["changed_count"] == 2
    migrated_ids = {
        yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])["kb_id"]
        for path in (active, archived)
    }
    assert len(migrated_ids) == 2
    assert all(
        len(review_id) == len("review_0123456789ab")
        and review_id.startswith("review_")
        for review_id in migrated_ids
    )

    repeated = subprocess.run(
        command,
        env=_scan_environment(),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert json.loads(repeated.stdout)["changed_count"] == 0
