"""
:module: workflow.wall
"""
from tests.support.directory_task_support import run_directory_tasks
from pathlib import Path
from contextlib import contextmanager
import json
import re
from unittest.mock import Mock
from types import SimpleNamespace

import pytest
import yaml

from management_portal.society_service import project_domain
from tests.support.project_deletion_test_support import _configure_project
from tests.support.paper_figure_transactions_test_support import figure_store
from management_portal.features.paper import assets as paper_assets, collection_jobs as paper_collection_jobs, figure_jobs as paper_figure_jobs, figures as paper_figures, notes as paper_notes, reading_jobs as paper_reading_jobs, refs as paper_refs, reviews as paper_reviews, state_store as paper_state_store, store as paper_store
from management_portal.resources.providers import project
from management_portal.resources.registry_store import RegistryWriter
from tests.support.registry_support import ProjectRegistryYaml
from tests.support.resident_delivery_test_support import delivery_resident, future_creation_store


def test_project_deletion_rejects_registered_symlink_without_touching_neighbor(monkeypatch, tmp_path):
    """注册路径是符号链接的 Project 拒绝删除，目录、注册表和归档都不变"""
    project_root, registry, archive, deleted = _configure_project(
        monkeypatch, tmp_path, lineages=(["lineage_aaaaaaaaaaaa"], []),
    )
    alias = project_root.parent / "Alias"
    alias.symlink_to(project_root, target_is_directory=True)
    document = yaml.safe_load(registry.read_text())
    document["projects"][0]["path"] = str(alias)
    registry.write_text(yaml.safe_dump(document))
    before = registry.read_bytes()
    seed_before = (project_root / "summary.md").read_bytes()
    with pytest.raises(ValueError, match="symbolic"):
        project_domain.delete_project("Example", "alice")
    assert alias.is_symlink() and project_root.is_dir()
    assert (project_root / "summary.md").read_bytes() == seed_before
    assert registry.read_bytes() == before
    assert not archive.exists()
    assert deleted == []


def test_project_deletion_rejects_instance_area_root_before_side_effects(monkeypatch, tmp_path):
    """Project 路径指向实例实际区域根目录时，删除在任何改动前被拒绝。"""
    from management_common.instance.manifest import current_instance
    project_root, registry, archive, deleted = _configure_project(
        monkeypatch, tmp_path, lineages=(["lineage_aaaaaaaaaaaa"], []),
    )
    target = current_instance().area('projects')
    target.mkdir(parents=True, exist_ok=True)
    document = yaml.safe_load(registry.read_text())
    document["projects"][0]["path"] = str(target)
    registry.write_text(yaml.safe_dump(document))
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="instance root, area root"):
        project_domain.delete_project("Example", "alice")
    assert project_root.is_dir() and target.is_dir()
    assert registry.read_bytes() == before
    assert not archive.exists()
    assert deleted == []


@pytest.mark.parametrize('internal', [False, True])
def test_project_deletion_cleans_owned_directory_inside_and_outside_areas(monkeypatch, tmp_path, internal):
    """注销项目后清理其明确登记的自有目录，区域内外均保留相邻内容。"""
    from management_common.instance.manifest import current_instance
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    _, registry, _, _ = _configure_project(monkeypatch, tmp_path)
    root = (current_instance().area('projects') if internal else tmp_path) / 'target'
    root.mkdir(parents=True)
    (root / 'content.md').write_text('owned or adopted content')
    neighbor = root.with_name('neighbor')
    neighbor.mkdir()
    (neighbor / 'keep.md').write_text('neighbor')
    document = yaml.safe_load(registry.read_text())
    document['projects'][0].update(path=str(root), directory={'owner_id': 'Example'})
    registry.write_text(yaml.safe_dump(document))

    project_domain.delete_project('Example', 'alice')

    assert yaml.safe_load(registry.read_text())['projects'] == []
    assert (root / 'content.md').read_text() == 'owned or adopted content'
    cleanup = get_directory_cleanup_store()
    jobs = cleanup.status(owner_id='Example')
    assert jobs
    assert all(job['status'] == 'pending' for job in jobs)
    run_directory_tasks(cleanup)
    assert not root.exists()
    assert all(job['status'] == 'completed' for job in cleanup.status(owner_id='Example'))
    assert (neighbor / 'keep.md').read_text() == 'neighbor'


@pytest.mark.parametrize("project_type", ["academic", "company", "personal", "other"])
def test_project_seed_is_staged_before_atomic_registration(monkeypatch, tmp_path, project_type):
    """种子在私有目录准备，完整目录和 Workspace 发布后才登记；种类单独持久化。"""
    share = tmp_path / "share"
    projects = share / "Projects"
    projects.mkdir(parents=True)
    registry = ProjectRegistryYaml()
    before = yaml.safe_dump({
        "schema_version": 1,
        "projects": [],
        "status_vocab": ["active"],
        "tag_vocab": [{"folder": "design"}],
    })
    registry.write_text(before)
    monkeypatch.setattr(project, "PROJECTS_ROOT", projects)
    held = []
    original_seed = project._write_project_seed_files
    original_mutate = project.project_registry.mutate

    @contextmanager
    def observe_lock(**options):
        assert (projects / 'Fixture' / 'workspace' / 'README.md').is_file()
        assert (projects / 'Fixture' / 'summary.md').read_text().startswith('# Fixture\n')
        with original_mutate(**options) as document:
            held.append(document)
            yield document
            held.clear()

    stages = []
    def observe_seed(stage, *args):
        assert not held
        assert stage.is_dir() and stage != projects / 'Fixture'
        assert stage.parent == projects and not (projects / 'Fixture').exists()
        assert yaml.safe_load(registry.read_text())['projects'] == []
        stages.append(stage)
        assert not (share / ".history").exists()
        result = original_seed(stage, *args)
        assert (stage / "summary.md").read_text().startswith("# Fixture\n")
        assert not (projects / "Fixture").exists()
        assert yaml.safe_load(registry.read_text())["projects"] == []
        return result

    monkeypatch.setattr(project.project_registry, "mutate", observe_lock)
    monkeypatch.setattr(project, "_write_project_seed_files", observe_seed)
    result = project.create_project({"id": "Fixture", "project_type": project_type})
    assert result["resource_id"] == "Fixture"
    assert not held
    assert len(stages) == 1 and not stages[0].exists()
    root = projects / "Fixture"
    for relative in ["agents", "knowledge_base/design", "workspace/HDD"]:
        assert (root / relative).is_dir()
    assert (root / "workspace/README.md").read_text().startswith("# Project Workspace")
    assert not any((root / name).exists() for name in ("article", "references", "agent_port", "src", "to_archive"))
    assert yaml.safe_load(registry.read_text())["projects"][0]["project_type"] == project_type


@pytest.mark.parametrize("failure", ["seed", "registry"])
def test_project_creation_retries_staged_or_published_files_after_failure(monkeypatch, tmp_path, failure):
    """种子或登记失败保留持久创建意图，同一操作重试复用身份并完成登记。"""
    share = tmp_path / "share"
    projects = share / "Projects"
    projects.mkdir(parents=True)
    registry = ProjectRegistryYaml()
    before = yaml.safe_dump({
        "schema_version": 1,
        "projects": [],
        "status_vocab": ["active"],
    })
    registry.write_text(before)
    before = registry.read_text()
    monkeypatch.setattr(project, "PROJECTS_ROOT", projects)
    payload = {"id": "Fixture", "project_type": "company"}
    stages = []
    with monkeypatch.context() as patch:
        if failure == "seed":
            def fail_seed(root, *_args):
                assert root.is_dir()
                stages.append(root)
                (root / "partial").write_text("fixture")
                raise OSError("synthetic seed failure")
            patch.setattr(project, "_write_project_seed_files", fail_seed)
        else:
            def fail_registry(*_args):
                raise OSError("synthetic registry failure")
            patch.setattr(RegistryWriter, "put", fail_registry)
        with pytest.raises(OSError, match=f"synthetic {failure}"):
            project.create_project(payload, operation_id='project-failure-retry')
    root = projects / 'Fixture'
    assert root.exists() == (failure == 'registry')
    assert registry.read_text() == before
    if failure == 'registry':
        (root / 'user.md').write_text('preserve published edits')
    else:
        assert (stages[0] / 'partial').read_text() == 'fixture'
    result = project.create_project(payload, operation_id='project-failure-retry')
    assert result['resource_id'] == 'Fixture'
    assert (root / 'workspace' / 'README.md').is_file() and not (root / 'partial').exists()
    assert all(not stage.exists() for stage in stages)
    assert [item['id'] for item in yaml.safe_load(registry.read_text())['projects']] == ['Fixture']
    if failure == 'registry':
        assert (root / 'user.md').read_text() == 'preserve published edits'
    assert project.create_project(payload, operation_id='project-failure-retry')['resource_id'] == 'Fixture'






def test_figure_delete_cannot_unlink_prefix_sibling(figure_store, tmp_path):
    """删除生成图时不会删到目录名前缀相同的相邻目录中的文件"""
    paper, metadata = figure_store
    sibling = tmp_path.parent / (tmp_path.name + "-neighbor")
    sibling.mkdir()
    protected = sibling / "keep.png"
    protected.write_bytes(b"fixture-neighbor")
    metadata.write_text(json.dumps([{"figure_id": "fig-001", "generated": [{"generated_id": "gen-one", "image_rel_path": "../" + sibling.name + "/keep.png"}]}]))
    paper_figure_jobs.delete_generated_figure({"paper_id": paper["id"], "figure_id": "fig-001", "generated_id": "gen-one"}, "alice")
    assert protected.read_bytes() == b"fixture-neighbor"


def test_figure_dedupe_stale_metadata_and_scoped_delete(figure_store, monkeypatch, tmp_path):
    """相同重绘请求复用在途项，即使元数据很旧也不重投；终态后新建，删除只影响指定项"""
    paper, metadata = figure_store
    launch = Mock(return_value="")
    monkeypatch.setattr("management_portal.features.paper.task_admission.enqueue", launch)
    payload = {"paper_id": paper["id"], "figure_id": "fig-001", "request": "fixture", "source_generated_id": "base"}
    first = paper_figure_jobs.start_figure_draft(payload, "alice")
    second = paper_figure_jobs.start_figure_draft(payload, "alice")
    assert first["generated"]["generated_id"] == second["generated"]["generated_id"]
    assert launch.call_count == 1
    figures = json.loads(metadata.read_text())
    figures[0]["generated"][0]["updated_at"] = 1
    metadata.write_text(json.dumps(figures))
    aged = paper_figure_jobs.start_figure_draft(payload, "alice")
    assert aged["generated"]["generated_id"] == first["generated"]["generated_id"]
    assert launch.call_count == 1
    # Age alone cannot prove a submitted model task has ended. Only a
    # definitive terminal result permits another generation.
    paper_figure_jobs._set_figure_generated_item(paper["id"], "fig-001", first["generated"]["generated_id"],
                                               {"status": "error", "error": "confirmed failure"})
    third = paper_figure_jobs.start_figure_draft(payload, "alice")
    assert third["generated"]["generated_id"] != first["generated"]["generated_id"]
    figures = json.loads(metadata.read_text())
    old = next(entry for entry in figures[0]["generated"] if entry["generated_id"] == first["generated"]["generated_id"])
    assert old["status"] == "error" and old["error"] == "confirmed failure"
    assert third["generated"]["source_generated_id"] == "base"
    before_neighbor = dict(old)
    image = tmp_path / "generated.png"
    image.write_bytes(b"fixture")
    paper_figure_jobs._set_figure_generated_item(paper["id"], "fig-001", third["generated"]["generated_id"], {"image_rel_path": image.name})
    paper_figure_jobs.delete_generated_figure({**payload, "generated_id": third["generated"]["generated_id"]}, "alice")
    assert not image.exists()
    assert next(entry for entry in json.loads(metadata.read_text())[0]["generated"] if entry["generated_id"] == old["generated_id"]) == before_neighbor
    with pytest.raises(KeyError):
        paper_figure_jobs.delete_generated_figure({**payload, "generated_id": "missing"}, "alice")


def test_note_creation_persists_markdown_deletion_preserves_neighbors(monkeypatch, tmp_path):
    """论文笔记创建时写入 Markdown 文件，删除一条笔记不影响其他笔记"""
    paper = {"id": "paper_0123456789ab", "title": "fixture"}
    monkeypatch.setattr(paper_store, "_ensure_data_root", lambda: None)
    monkeypatch.setattr(paper_notes, "_all_papers", lambda: [paper])
    monkeypatch.setattr(paper_notes, "_paper_by_id", lambda *_args: paper)
    monkeypatch.setattr(paper_notes, "_paper_store_file", lambda *_args: tmp_path / "notes")
    first = paper_notes.create_note({"paper_id": paper["id"], "body": "first"}, "alice")
    second = paper_notes.create_note({"paper_id": paper["id"], "body": "second"}, "alice")
    assert "first" in (tmp_path / "notes" / (first["note_id"] + ".md")).read_text()
    before = (tmp_path / "notes" / (second["note_id"] + ".md")).read_bytes()
    paper_notes.delete_note({"note_id": first["note_id"]}, "alice")
    assert paper_state_store.records("notes") == [second]
    assert (tmp_path / "notes" / (second["note_id"] + ".md")).read_bytes() == before


@pytest.mark.parametrize("mode", ["missing", "done", "partial_error"])
def test_assets_worker_records_skip_counts_errors_and_stable_paper(monkeypatch, tmp_path, mode):
    """论文资源提取任务在 PDF 缺失时记为跳过、部分失败时记为错误，运行记录归属同一论文"""
    paper_id = "paper_0123456789ab"
    pdf = tmp_path / "fixture.pdf"
    if mode != "missing":
        pdf.write_bytes(b"%PDF-fixture")
    records = []
    monkeypatch.setattr(paper_assets, "_paper_run_record_by_job_id", lambda *_args: None)
    monkeypatch.setattr(paper_assets, "_write_paper_run_record", lambda identity, patch: records.append((identity, patch)))
    monkeypatch.setattr(paper_assets, "_update_paper_run_record", lambda identity, patch: records.append((identity, patch)))
    monkeypatch.setattr(paper_assets, "_paper_asset_lock_path", lambda: tmp_path / "assets.lock")
    monkeypatch.setattr(paper_assets, "_paper_by_id", lambda *_args: {"id": paper_id})
    monkeypatch.setattr(paper_assets, "_local_pdf_for_paper", lambda *_args: pdf)
    refs = Mock(side_effect=OSError("synthetic refs failure")) if mode == "partial_error" else Mock(return_value={"count": 2})
    figures = Mock(return_value={"count": 3})
    monkeypatch.setattr(paper_assets, "extract_refs", refs)
    monkeypatch.setattr(paper_assets, "extract_figures", figures)
    paper_assets.enqueue("assets", "fixture-assets", {"paper_id": paper_id}, actor="fixture")
    result = paper_assets._run_assets_job(paper_id, actor="fixture", job_id="fixture-assets")
    assert all(identity == paper_id for identity, _patch in records)
    assert [patch["status"] for _identity, patch in records] == ["queued", "running", {"missing": "skipped", "done": "done", "partial_error": "error"}[mode]]
    if mode == "missing":
        refs.assert_not_called()
        figures.assert_not_called()
    else:
        assert result["figures"] == 3
        assert bool(result["errors"]) == (mode == "partial_error")




@pytest.mark.parametrize("mode", ["done", "write_error", "extract_error"])
def test_deep_read_real_analysis_persistence_and_error_terminal(monkeypatch, tmp_path, mode):
    """精读任务成功时写入分析文件并标记 analysis_ready，写入或文本提取失败时以错误结束"""
    from tests.support.paper_deep_read_execution_boundary_test_support import _install_job, _result
    original_writer = paper_reading_jobs._write_analysis_file
    state = {"job_id": "fixture-deep", "paper_id": "paper_0123456789ab", "status": "queued", "created_by": "fixture"}
    _install_job(monkeypatch, tmp_path, state)
    path = tmp_path / "analysis.md"
    monkeypatch.setattr(paper_reading_jobs, "_write_analysis_file", original_writer)
    monkeypatch.setattr(paper_reading_jobs, "_paper_store_file", lambda *_args: path)
    fields = Mock(return_value={})
    monkeypatch.setattr(paper_reading_jobs, "_update_paper_fields", fields)
    completion = Mock(return_value=_result("# Synthetic Analysis\n" + paper_reading_jobs.DEEP_READ_HEADINGS + "\nfixture"))
    monkeypatch.setattr('management_portal.features.paper.projection.turn', completion)
    if mode == "write_error":
        original_write = Path.write_text
        def fail_analysis(target, *args, **kwargs):
            if target == path:
                raise OSError("synthetic analysis write failure")
            return original_write(target, *args, **kwargs)
        monkeypatch.setattr(Path, "write_text", fail_analysis)
    if mode == "extract_error":
        monkeypatch.setattr(paper_reading_jobs, "_extract_pdf_text", Mock(side_effect=OSError("synthetic extraction failure")))
    paper_reading_jobs._run_deep_read_job(state["job_id"])
    assert state["status"] == ("done" if mode == "done" else "error")
    if mode == "done":
        assert "Synthetic Analysis" in path.read_text()
        assert path.with_suffix(".usage.json").exists()
        assert fields.call_args.args[1]["status"] == "analysis_ready"
    else:
        fields.assert_not_called()
        assert "synthetic" in state["error"]
    if mode == "extract_error":
        completion.assert_not_called()


@pytest.mark.parametrize("terminal", [False, True])
def test_exp_start_deduplicates_or_deletes_stale_job(monkeypatch, terminal):
    """启动 Exp 复用在途任务，旧时间戳不触发重投，确认终态后才新建任务"""
    from management_common.tasks.store import list_tasks
    from management_portal.features.paper.job_records import claim_now

    paper = {"id": "paper_0123456789ab", "title": "fixture"}
    paper_state_store.append("exp_jobs", {
        "job_id": "old", "paper_id": paper["id"], "status": "error" if terminal else "queued",
        "created_at": 1, "created_by": "fixture",
    })
    if not terminal:
        with paper_state_store.database().transaction() as connection:
            assert claim_now(connection, "paper-exp", "old", 90)
    old = paper_state_store.get("exp_jobs", "old")
    assert old["status"] == ("error" if terminal else "running")
    monkeypatch.setattr(paper_reading_jobs, "_paper_by_id", lambda _paper_id: paper)
    result = paper_reading_jobs.start_exp({"paper_id": paper["id"]}, "fixture")
    jobs = paper_state_store.records("exp_jobs")
    if not terminal:
        assert result["job_id"] == "old" and jobs == [old]
    else:
        assert result["job_id"] != "old"
        assert jobs[0] == old
        assert [job["job_id"] for job in jobs] == ["old", result["job_id"]]
        assert jobs[1]["status"] == "queued"
    with paper_state_store.database().read() as connection:
        tasks = list_tasks(connection, kind="paper-exp", subject=paper["id"])
    assert {task["task_id"]: (task["state"], task["actor"]) for task in tasks} == (
        {"old": ("failed", "fixture"), result["job_id"]: ("queued", "fixture")}
        if terminal else {"old": ("running", "fixture")}
    )


@pytest.mark.parametrize("failure", [False, True])
def test_exp_real_markdown_commit_and_write_failure(monkeypatch, tmp_path, failure):
    """Exp 保存失败保留生成结果，重试保存不重新生成"""
    paper = {"id": "paper_0123456789ab", "title": "fixture", "_store_root": str(tmp_path)}
    state = {"job_id": "fixture-exp", "paper_id": paper["id"], "created_by": "fixture", "status": "queued"}
    paper_state_store.append("exp_jobs", state)
    path = tmp_path / "exp.md"
    monkeypatch.setattr(paper_reading_jobs, "_notify_paper_projection", lambda *args, **kwargs: None)
    monkeypatch.setattr(paper_reading_jobs, "get_paper_detail", lambda *_args, **_kwargs: {"paper": paper})
    extraction = "# Synthetic Experiment\n" + "\n".join(f"## {name}" for name in paper_reading_jobs.EXP_SECTIONS)
    generate = Mock(return_value=(extraction, {"model": "fixture"}))
    monkeypatch.setattr(paper_reading_jobs, "_generate_exp_extraction", generate)
    monkeypatch.setattr(paper_reading_jobs, "_paper_store_file", lambda *_args: path)
    monkeypatch.setattr(paper_reading_jobs, "PAPER_STORE", SimpleNamespace(update_paper=Mock(return_value={})))
    if failure:
        path.mkdir()
    owner = paper_reading_jobs.paper_job_ownership
    state = {}

    def run_and_observe(job_id):
        paper_reading_jobs._run_exp_job(job_id)
        # Observe the outcome before the attempt releases its lease for retry.
        state.update(paper_state_store.get("exp_jobs", job_id))

    assert owner.run("fixture-exp", run_and_observe, adapter=owner.TableAdapter("exp_jobs"))
    assert state["status"] == ("running" if failure else "done")
    if not failure:
        assert state["exp_path"] == str(path)
        assert "Synthetic Experiment" in path.read_text()
    else:
        assert state["error"]
        assert state["step"] == "saving result"
        assert not path.is_file()
        retry = paper_state_store.get("exp_jobs", "fixture-exp")
        assert retry["status"] == "queued" and retry["step"] == "saving result"
        assert retry["usage"]["_job_execution"]["validated_exp"]["content"] == extraction
        path.rmdir()
        assert owner.run("fixture-exp", paper_reading_jobs._run_exp_job, adapter=owner.TableAdapter("exp_jobs"))
        assert paper_state_store.get("exp_jobs", "fixture-exp")["status"] == "done"
        assert path.read_text().rstrip().endswith(extraction)
    generate.assert_called_once()


def test_exp_that_is_not_an_extraction_is_an_error_and_is_not_saved(monkeypatch, tmp_path):
    """Paper Exp 返回的不是实验拆解时任务失败且不保存

    Exp 回复缺少规定小节（少于三分之一）时任务以错误结束，不写入 exp.md。

    :module: workflow.paper
    :importance: P1
    :aspects: functional, behavior
    """
    paper = {"id": "paper_0123456789ab", "title": "fixture", "_store_root": str(tmp_path)}
    state = {"job_id": "fixture-exp", "paper_id": paper["id"], "created_by": "fixture", "status": "queued"}
    paper_state_store.append("exp_jobs", state)
    path = tmp_path / "exp.md"
    monkeypatch.setattr(paper_reading_jobs, "_notify_paper_projection", lambda *args, **kwargs: None)
    monkeypatch.setattr(paper_reading_jobs, "get_paper_detail", lambda *_args, **_kwargs: {"paper": paper})
    narration = "我先读取环境配置与注册信息，确认产物位置。```bash\ncat agent_profile.yaml\n```"
    monkeypatch.setattr(paper_reading_jobs, "_generate_exp_extraction", lambda *_args, **_kwargs: (narration, {"model": "fixture"}))
    monkeypatch.setattr(paper_reading_jobs, "_paper_store_file", lambda *_args: path)
    owner = paper_reading_jobs.paper_job_ownership
    owner.run("fixture-exp", paper_reading_jobs._run_exp_job, adapter=owner.TableAdapter("exp_jobs"))
    state = paper_state_store.get("exp_jobs", "fixture-exp")
    assert state["status"] == "error"
    assert "Exp 返回的不是规定产物" in state["error"]
    assert not path.exists()


@pytest.mark.parametrize("action,error,status", [("entries", FileNotFoundError("missing"), 404), ("entries", FileExistsError("exists"), 409), ("file", ValueError("invalid"), 400), ("file", PermissionError("denied"), 403), ("upload", "too_large", 413)])
def test_article_actual_http_branch_roles_and_error_mapping(monkeypatch, action, error, status):
    """Article 工作区写入先校验资源权限，并把后端错误映射为 404、409、400、403、413"""
    # The Article workspace writes go through ArticlesHttp.workspace (the route table's handler).
    from management_portal.features.article import files as article_files
    from management_portal.features.article.http import ArticlesHttp
    from management_portal.web.http_request_body import RequestBodyTooLarge

    require = Mock()
    if error == "too_large":
        error = RequestBodyTooLarge("fixture upload too large")
    for name in ["create_article_entry", "write_article_file", "upload_article_file"]:
        monkeypatch.setattr(article_files, name, Mock(side_effect=error))
    monkeypatch.setattr(article_files, "ARTICLE_UPLOAD_MAX_BYTES", 1024)
    http = ArticlesHttp(
        respond=lambda _request, code, payload: (code, payload),
        exception_response=lambda _request, exc: (500, {"error": str(exc)}),
        read_json=Mock(side_effect=error) if action == "upload" else (lambda _request: {"path": "main.tex", "content": "fixture"}),
        read_multipart=Mock(), multipart_limit=lambda size: size, body_too_large=RequestBodyTooLarge,
        session_actor=lambda _request: "fixture", require_resource=require, notify_index=Mock(),
        texlab_backend=Mock(), resource_service=Mock(),
        serve_media=Mock(), serve_download=Mock(), media_content_type=Mock(),
    )
    response = http.workspace(SimpleNamespace(headers={}), None, "fixture",
                              {"article_id": "article_0123456789ab", "action": action})
    assert response[0] == status
    require.assert_called_once_with("article_0123456789ab", "fixture")


def test_texlab_diagnostics_are_per_session_and_not_restored(tmp_path):
    """TexLab 诊断按会话保存且返回副本，重新创建会话时不恢复旧诊断"""
    from management_portal.features.article.texlab_backend import TexLabSession
    first = TexLabSession("article_0123456789ab", tmp_path)
    first._diagnostics["file:///fixture.tex"] = [{"message": "fixture"}]
    snapshot = first.diagnostics()
    snapshot["file:///fixture.tex"][0]["message"] = "changed"
    assert first.diagnostics()["file:///fixture.tex"][0]["message"] == "fixture"
    restarted = TexLabSession("article_0123456789ab", tmp_path)
    assert restarted.diagnostics() == {} and restarted.process is None


@pytest.mark.parametrize("kind", ["review", "note"])
@pytest.mark.parametrize("unlink_fails", [False, True])
def test_paper_delete_removes_markdown_and_index_or_restores_index(monkeypatch, tmp_path, kind, unlink_fails):
    """删除论文评审或笔记时一并删除 Markdown 与索引，文件删除失败时索引保持原状"""
    identity_key = kind + "_id"
    identity = "review_0123456789ab" if kind == "review" else "note-fixture"
    neighbor_id = "review_abcdef012345" if kind == "review" else "note-neighbor"
    records = [{identity_key: identity, "paper_id": "paper_0123456789ab"}, {identity_key: neighbor_id, "paper_id": "paper_0123456789ab"}]
    for record in records:
        paper_state_store.append(kind + "s", record)
    directory = tmp_path / (kind + "s")
    directory.mkdir()
    target = directory / (identity + ".md")
    target.write_text("target")
    neighbor = directory / (neighbor_id + ".md")
    neighbor.write_text("neighbor")
    monkeypatch.setattr(paper_store, "_ensure_data_root", lambda: None)
    monkeypatch.setattr(paper_reviews, "_paper_by_id", lambda *_args: {"id": "paper_0123456789ab"})
    monkeypatch.setattr(paper_notes, "_paper_by_id", paper_reviews._paper_by_id)
    monkeypatch.setattr(paper_reviews, "_paper_store_file", lambda *_args: directory)
    monkeypatch.setattr(paper_notes, "_paper_store_file", paper_reviews._paper_store_file)
    remove = paper_reviews.delete_review if kind == "review" else paper_notes.delete_note
    if unlink_fails:
        original_unlink = Path.unlink
        def failed_unlink(path, *args, **kwargs):
            if path == target:
                raise OSError("synthetic unlink failure")
            return original_unlink(path, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", failed_unlink)
        with pytest.raises(OSError, match="synthetic unlink"):
            remove({identity_key: identity}, "fixture")
        assert paper_state_store.records(kind + "s") == records
        assert target.read_text() == "target"
    else:
        remove({identity_key: identity}, "fixture")
        assert not target.exists()
        assert paper_state_store.records(kind + "s") == [records[1]]
    assert neighbor.read_text() == "neighbor"


def test_figure_extract_real_synthetic_pdf_rebuilds_metadata(figure_store, monkeypatch, tmp_path):
    """从 PDF 提取图表时重建元数据，图表获得不透明 ID 与序号且不留临时页面文件"""
    from tests.support.paper_figure_contract_test_support import write_synthetic_axes_pdf
    paper, metadata = figure_store
    source = tmp_path / "synthetic.pdf"
    write_synthetic_axes_pdf(source)
    monkeypatch.setattr(paper_figures, "_local_pdf_for_paper", lambda *_args: source)
    monkeypatch.setattr(paper_figures, "_figures_dir", lambda *_args: tmp_path / "figures")
    result = paper_figures.extract_figures({"paper_id": paper["id"]}, "fixture")
    stored = json.loads(metadata.read_text())
    assert result["count"] == len(stored) == 1
    # A newly extracted figure gets an opaque identity that survives reordering; its position is the index.
    assert re.fullmatch(r"fig-[0-9a-f]{24}", stored[0]["figure_id"]) and stored[0]["index"] == 1
    assert (tmp_path / stored[0]["image_rel_path"]).is_file()
    assert not list((tmp_path / "figures/extracted").glob("_page*"))


def test_reference_registration_reuses_or_registers_and_returns_detail(monkeypatch):
    """登记参考文献时复用已登记论文，否则查元数据后登记，两种情况都返回论文详情"""
    paper = {"id": "paper_0123456789ab", "title": "Existing"}
    ref = {"ref_id": "fixture", "paper_id": "paper_abcdef012345", "title": "Reference", "registered_paper_id": paper["id"]}
    papers = [paper]
    monkeypatch.setattr(paper_refs, "_ref_context", lambda *_args: ({"id": ref["paper_id"]}, ref, [ref]))
    monkeypatch.setattr(paper_refs, "_all_papers", lambda: papers)
    monkeypatch.setattr(paper_refs, "_paper_public", lambda value: dict(value))
    monkeypatch.setattr(paper_refs, "get_paper_detail", lambda identity: {"id": identity})
    lookup = Mock(return_value={"title": "Resolved Reference", "source_url": "https://fixture.invalid"})
    monkeypatch.setattr(paper_refs, "_lookup_ref_metadata", lookup)
    register = Mock(return_value=paper)
    monkeypatch.setattr(paper_refs, "PAPER_STORE", SimpleNamespace(register=register))
    writes = Mock()
    monkeypatch.setattr(paper_refs, "_write_store_refs", writes)
    first = paper_refs.register_ref({"ref_id": "fixture"}, "fixture")
    assert first["paper"]["id"] == paper["id"] and first["detail"]["id"] == paper["id"]
    lookup.assert_not_called()
    register.assert_not_called()
    papers.clear()
    second = paper_refs.register_ref({"ref_id": "fixture", "paper_id": ref["paper_id"]}, "fixture")
    lookup.assert_called_once()
    register.assert_called_once()
    assert second["ref"]["registered_paper_id"] == paper["id"]
    assert writes.call_args.args[0] == ref["paper_id"]


def test_collector_job_listed_and_deleted_by_other_users_keeps_runtime_binding(delivery_resident):
    """删除收集任务后，原作者、Resident 输入和 Lineage 仍可从各自的持久记录核对。"""
    from management_common.state import deletions
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service.resident.catalog import get_catalog
    from management_portal.society_service.resident.conversation_stream import get_repository

    kind = "paper-collection"
    rid = delivery_resident["resident_id"]
    lineage_id = get_catalog().get(rid)["lineage_id"]
    message_id = "msg_collector_fixture"
    repository = get_repository()
    repository.accept_user_message(rid, {
        "role": "user", "author_id": "alice", "message_id": message_id,
        "business_ref": "paper-collector:fixture", "created_at": "2026-11-10T00:00:00Z",
        "content_parts": [{"type": "text", "text": "Collect papers"}],
    })
    invocation = {"resident_id": rid, "lineage_id": lineage_id, "input_message_id": message_id}
    paper_state_store.append("collector_jobs", {
        "job_id": "fixture", "created_by": "alice", "status": "done",
        "updated_at": 1700000000.0, "invocation": invocation,
    })
    job, = paper_collection_jobs.list_paper_collection_jobs("bob")["jobs"]
    assert job["created_by"] == "alice"
    assert {key: job["invocation"][key] for key in invocation} == invocation
    assert paper_collection_jobs.delete_paper_collection_job({"job_id": "fixture"}, "bob")["ok"]
    assert paper_state_store.collection_job("fixture") is None
    assert paper_collection_jobs.list_paper_collection_jobs("bob")["jobs"] == []
    with store.database().read() as connection:
        deleted = deletions.get(connection, kind, "fixture")
        completed = store.read_task(connection, kind, "fixture")
    assert (deleted["owner_id"], deleted["deleted_by"]) == ("alice", "bob")
    assert (completed["actor"], completed["state"]) == ("alice", "succeeded")
    message = repository.stored_message(rid, message_id)
    assert (message["message_id"], message["author_id"], message["business_ref"]) == (
        message_id, "alice", "paper-collector:fixture",
    )
    assert get_catalog().get(rid)["lineage_id"] == lineage_id

    # Deleting active work requests cancellation; its leased owner settles it.
    paper_state_store.append("collector_jobs", {"job_id": "active", "created_by": "alice", "status": "queued"})
    paper_collection_jobs.delete_paper_collection_job({"job_id": "active"}, "bob")
    with store.database().transaction() as connection:
        task = store.read_task(connection, kind, "active")
        assert task["cancel_requested_at"] is not None
        attempt = store.claim_one(connection, "collector-test", kind, "active",
                                  owner_service=task["owner_service"], lease_seconds=60)
    with attempt_scope(attempt):
        paper_collection_jobs.cancel_task("active", attempt["payload"])
    with store.database().read() as connection:
        assert store.read_task(connection, kind, "active")["state"] == "cancelled"
