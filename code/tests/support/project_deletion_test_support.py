"""Shared test fixtures for project deletion."""

from __future__ import annotations
from pathlib import Path
from contextlib import contextmanager
import pytest
from management_portal.society_service import project_domain
from tests.support.registry_support import ProjectRegistryYaml, write_projects


def _configure_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *,
                       lineages: tuple[list[str], list[str]] = ([], [])):
    projects_root = tmp_path / "Projects"
    project_root = projects_root / "Example"
    project_root.mkdir(parents=True)
    seeds = {"agent_port/boot.md": "# Example project guide\n", "agent_port/index.md": "# agent_port index\n",
             "summary.md": "# Example\n\n## 1. Project goals\ntest project\n"}
    for relative, content in seeds.items():
        target = project_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (project_root / "notes.md").write_text("Business content that goes with the project.\n", encoding="utf-8")
    registry = ProjectRegistryYaml()
    write_projects({"schema_version": 1, "projects": [
        {"id": "Example", "path": str(project_root), "description": "test project",
         "directory": {"owner_id": "Example"}},
    ]})
    archive = tmp_path / "archive" / "project_deletions.json"
    deleted: list[str] = []

    from management_portal.society_service.lineage import lifecycle as lineage_lifecycle

    def delete_lineage(lineage_id, actor):
        deleted.append(lineage_id)
        return {"deleted_resident_ids": [lineage_id.replace("lineage_", "resident_")]}

    monkeypatch.setattr(project_domain, "PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(project_domain, "_project_lineage_ids", lambda identities: lineages)
    @contextmanager
    def prepare(lineage_id, actor):
        yield lambda: delete_lineage(lineage_id, actor)
    monkeypatch.setattr(lineage_lifecycle, "prepare_lineage_deletion", prepare)
    return project_root, registry, archive, deleted


def isolated_cleanup_worker(monkeypatch):
    """Run a single frozen cleanup through the real leased handlers and local RPC receivers."""
    from management_common.state import cleanup_rpc, deletions
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources import isa as resource_isa
    from management_portal.hatg import kernel

    from management_portal.society_service import isa as society_isa
    from management_portal.web.web_isa import build_kernel as build_web_kernel
    from tests.support.runtime_configuration_support import configure_service_mode
    configure_service_mode("web", "local")
    for build in (resource_isa.build_kernel, society_isa.build_kernel, build_web_kernel):
        local = build()
        local.store.install()
        monkeypatch.setitem(kernel._KERNELS, local.owner, local)

    def local_exchange(service, addresses, method, params, *, actor, **kwargs):
        assert method == cleanup_rpc.METHOD
        target = next(name for name, short in deletions.SERVICES.items() if short == service)
        return cleanup_rpc.receive(target, actor, **params)
    monkeypatch.setattr(cleanup_rpc, 'exchange', local_exchange)


    def run(cause, *, service='SocietyService'):
        kind = deletions.cleanup_kind(service)
        with tasks.database().transaction() as conn:
            current = tasks.read_task(conn, kind, cause)
            if current['state'] == 'succeeded':
                return
            attempt = tasks.claim_one(conn, 'fixture-worker', kind, cause,
                                      owner_service=service, lease_seconds=60)
        assert attempt is not None
        try:
            with attempt_scope(attempt):
                cleanup_rpc.run_cleanup(cause, attempt['payload'])
        except Exception as exc:
            with tasks.database().transaction() as conn:
                assert tasks.finish(conn, attempt, delay=0.001, error=str(exc))
            raise
        with tasks.database().transaction() as conn:
            assert tasks.finish(conn, attempt)
    return run


def finish_project_cleanup(project_id, monkeypatch):
    from management_common.state import deletions
    from management_common.tasks import store

    with store.database().readonly_snapshot() as conn:
        deletion = deletions.get(conn, 'project', project_id)
    isolated_cleanup_worker(monkeypatch)(deletion['cause'])
