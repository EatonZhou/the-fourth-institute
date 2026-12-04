import json
import time

import pytest

from management_portal.features.paper import figure_recovery, figures, job_recovery, reading_jobs
from management_portal.features.paper import state_store as store


def indexed():
    with store.database().read() as connection:
        return [row[0] for row in connection.execute("SELECT paper_id FROM active_figure_papers ORDER BY paper_id")]


def test_index_and_offline_migration(isolated_portal_case, monkeypatch):
    with isolated_portal_case() as root:
        paper_id = "paper_0123456789ab"
        paper = {"id": paper_id, "_store_root": str(root)}
        (root / "manifest.json").write_text(json.dumps({"paper_id": paper_id}))
        owner = {"directories": [{"path": str(root)}]}
        registry = figure_recovery.get_registry_store()
        monkeypatch.setattr(registry, "readonly_snapshot", lambda collection: (1, {paper_id: owner}))
        monkeypatch.setattr(figures, "_notify_paper_projection", lambda *a, **k: None)
        entries = [{"figure_id": "f1", "generated": [{"generated_id": "g1", "status": "queued"}]}]
        figures._write_figures(paper, entries)
        assert indexed() == [paper_id]
        figure_recovery.mark_active(paper_id, False)
        assert figure_recovery.migrate()["add"] == [paper_id]
        assert indexed() == []
        assert figure_recovery.migrate(apply=True)["add"] == [paper_id]
        assert figure_recovery.migrate(apply=True)["add"] == []
        figures._write_figures(paper, [])
        assert indexed() == []
        (root / "manifest.json").write_text(json.dumps({"paper_id": "other"}))
        with pytest.raises(ValueError, match="owner mismatch"):
            figure_recovery.migrate(apply=True)


def test_election_and_expiring_claim(isolated_portal_case, monkeypatch):
    with isolated_portal_case():
        expires = time.time() + .3
        store.append("deep_read_jobs", {"job_id": "recover", "status": "running",
                     "resident_handoff": {"_execution_lease": {"expires_at": expires}}})
        seen = []
        class Stop:
            stopped = False
            def is_set(self):
                return self.stopped
            def wait(self, delay):
                if delay is None:
                    self.stopped = True
                else:
                    time.sleep(delay)
                return self.stopped
        def launch(job):
            assert time.time() >= expires
            seen.append(job["job_id"])
            # A second Web lifespan tries a different Postgres session.
            job_recovery.recovery_loop(Stop())
        monkeypatch.setattr(reading_jobs, "_launch_deep_read_business_task", launch)
        job_recovery.recovery_loop(Stop())
        assert seen == ["recover"]


def test_active_figure_recovery_only_loads_indexed_package(isolated_portal_case, monkeypatch):
    from management_portal.features.paper import figure_jobs
    with isolated_portal_case() as root:
        paper_id = "paper_0123456789ab"
        paper = {"id": paper_id, "_store_root": str(root)}
        (root / "manifest.json").write_text(json.dumps({"paper_id": paper_id}))
        monkeypatch.setattr(figures, "_notify_paper_projection", lambda *a, **k: None)
        figures._write_figures(paper, [{"figure_id": "f", "explanation_status": "done", "generated": [
            {"generated_id": "done", "status": "done"}, {"generated_id": "draft", "status": "running"}]}])
        lookups = []
        def get(kind, pid):
            lookups.append((kind, pid))
            return {"directories": [{"path": str(root)}]}
        monkeypatch.setattr(figure_recovery.get_registry_store(), "get", get)
        seen = []
        monkeypatch.setattr(figure_jobs, "_resume_figure_task",
                            lambda paper, figure, item: seen.append((paper["id"], item["generated_id"])))
        class Stop:
            def is_set(self):
                return False
            def wait(self, delay):
                assert delay is None
                return True
        job_recovery.recovery_loop(Stop())
        assert lookups == [("paper", paper_id)]
        assert seen == [(paper_id, "draft")]


@pytest.mark.parametrize("kind", ["explanation", "draft"])
def test_explicit_retry_launches_saved_figure_receipt(kind, isolated_portal_case, monkeypatch):
    from management_portal.features.paper import figure_jobs
    with isolated_portal_case() as root:
        paper = {"id": "paper_0123456789ab", "_store_root": str(root)}
        receipt = {"resident_id": "resident_original", "input_message_id": "msg_original"}
        figure = {"figure_id": "f", "explanation_status": "error", "explanation_invocation": receipt,
                  "generated": [{"generated_id": "original", "request": "edit", "status": "error",
                                 "invocation": receipt}]}
        monkeypatch.setattr(figures, "_notify_paper_projection", lambda *a, **k: None)
        monkeypatch.setattr(figure_jobs, "_paper_by_id", lambda pid: paper)
        figures._write_figures(paper, [figure])
        calls = []

        def launch(paper, figure_id, *args, **kwargs):
            saved, = figures._load_figures(paper)
            operation = saved if kind == "explanation" else saved["generated"][0]
            if kind == "draft":
                assert args[0] == operation["generated_id"] == "original"
                assert len(saved["generated"]) == 1
            assert operation["explanation_status" if kind == "explanation" else "status"] == "queued"
            assert operation["_job_execution"]["stages"]["figure"] == {"intent": True, "receipt": receipt}
            calls.append(figure_id)

        monkeypatch.setattr(figure_jobs, "_start_figure_explain_task" if kind == "explanation"
                            else "_start_figure_draft_task", launch)
        start = figure_jobs.start_figure_explanation if kind == "explanation" else figure_jobs.start_figure_draft
        payload = {"paper_id": paper["id"], "figure_id": "f", "request": "edit"}
        assert start(payload, "caller")["status"] == "queued"
        assert start(payload, "caller")["status"] == "queued"
        assert calls == ["f"]
