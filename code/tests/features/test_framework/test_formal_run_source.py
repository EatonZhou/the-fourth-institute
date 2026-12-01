"""正式本地测试的固定源码与 Workspace 导出边界。

:module: operations.test-framework
:profiles: local.fixture
:risk: no-external-side-effects
"""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from management_portal.features.test_framework import catalog, executor, run_source
from management_portal.features.test_framework.records import RunCoordinator, RunRecords


def git(repo, *arguments):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         *arguments], text=True,
    ).strip()


@pytest.fixture
def committed_code(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    git(repo, "init", "--quiet")
    code = repo / "code"
    (code / "scripts").mkdir(parents=True)
    (code / "scripts/build_frontend_assets.py").write_text(
        "from pathlib import Path\n"
        "Path('browser.js').write_text(Path('input.txt').read_text())\n"
        "print('TFI_FRONTEND_OUTPUTS=[\"browser.js\"]')\n",
        encoding="utf-8",
    )
    (code / "input.txt").write_text("committed")
    (code / "package.json").write_text("{}")
    git(repo, "add", "code")
    git(repo, "commit", "--quiet", "-m", "Fixture source")
    (repo / "dependencies").mkdir()
    (repo / "dependencies/runtime").write_text("packaged")
    (code / "node_modules").mkdir()
    (code / "node_modules/installed").touch()
    return code


def test_local_admission_and_executor_use_one_pinned_git_export(committed_code, tmp_path, monkeypatch):
    """正式入口在受理时固定提交，分片共享 Workspace 导出与生成资产。"""
    code = committed_code
    repo = code.parent
    commit = git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(catalog, "ROOT", code)
    monkeypatch.setattr(executor, "ROOT", code)
    features = tmp_path / "features"
    monkeypatch.setattr(run_source, "configuration",
                        lambda: SimpleNamespace(manifest=SimpleNamespace(area=lambda name: features)))
    records = RunRecords(tmp_path / "state/runs.json")
    coordinator = RunCoordinator(records, tmp_path / "artifacts", launch=lambda run_id: None)
    monkeypatch.setattr(coordinator, "remove_orphan_artifacts", lambda: [])
    selected = [{"case_id": "test_111111111111", "implementation": {"id": "impl-1111111111111111"}}]
    groups = [{"group_id": name, "runner": "pytest", "item_indexes": [0]} for name in ("one", "two")]
    accepted = coordinator.start({"executable": True, "selected": selected, "execution": {"groups": groups}}, "alice")
    assert accepted["plan"]["source_commit"] == commit

    (code / "input.txt").write_text("later commit")
    git(repo, "add", "code/input.txt")
    git(repo, "commit", "--quiet", "-m", "Later source")
    (code / "untracked.txt").touch()
    before = git(repo, "worktree", "list", "--porcelain")
    diagnostics = []

    def factory(group, selected, *, root, source_files):
        def inspect(_context):
            diagnostics.append(root)
            assert (root / "input.txt").read_text() == "committed"
            assert (root / "browser.js").read_text() == "committed"
            assert (root / "node_modules/installed").is_file()
            assert (root.parent / "dependencies/runtime").read_text() == "packaged"
            assert {"input.txt", "browser.js"}.issubset(source_files)
            assert not (root / "untracked.txt").exists()
            assert not (root.parent / ".git").exists()
            return {}
        return SimpleNamespace(run=inspect)

    monkeypatch.setattr(executor, "group_runner", factory)
    assert executor.LocalRunExecutor(records, coordinator.run_root, flush_seconds=0.01).run(accepted["run_id"]) == "passed"
    assert len(diagnostics) == 2 and diagnostics[0] == diagnostics[1]
    assert diagnostics[0].is_relative_to(features / "test-framework/workspace")
    assert not diagnostics[0].exists()
    assert git(repo, "worktree", "list", "--porcelain") == before


def test_git_export_refuses_mismatched_installed_dependency_manifest(committed_code, tmp_path):
    """已安装的前端依赖须对应冻结清单，变更后明确拒绝混用。"""
    commit = run_source.committed_source(committed_code)
    (committed_code / "package.json").write_text(json.dumps({"name": "different"}))
    directory = tmp_path / "workspace-export"
    directory.mkdir()
    with pytest.raises(ValueError, match="Installed test dependencies differ.*package.json"):
        run_source.export_source(committed_code, commit, directory)
