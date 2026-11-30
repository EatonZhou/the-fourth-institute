"""Shared test fixtures for paper deep read artifact recovery."""

from contextlib import nullcontext
from copy import deepcopy
import hashlib
import pytest
from management_portal.hatg import isa_client; from management_portal.features.paper import projection as paper_projection, reading_jobs as jobs; from management_portal import permission_system


@pytest.fixture
def recovery(monkeypatch, tmp_path, request):
    paper_id, resident_id, input_id = "paper_0123456789ab", "resident_0123456789ab", "msg_original"
    original = {"job_id": "deep-read-failed", "paper_id": paper_id, "status": "error", "error": "9 sections, 0 found",
                "created_by": "old-caller", "resident_id": resident_id, "resident_input_message_id": input_id,
                "resident_handoff": paper_projection.receipt_from_resident_handle({"resident_id": resident_id, "message_id": input_id})}
    records = {original["job_id"]: deepcopy(original)}
    content = "# Analysis\n" + jobs.DEEP_READ_HEADINGS
    message = {"message_id": "msg_forwarded", "author_id": resident_id, "role": "user",
               "content_parts": [{"type": "text", "text": content}]}
    payload = {"paper_id": paper_id, "job_id": original["job_id"], "input_message_id": input_id,
               "source_resident_id": "resident_abcdefabcdef", "source_message_id": "msg_forwarded",
               "content_sha256": hashlib.sha256(content.encode()).hexdigest()}
    state = {"message_id": input_id, "state": "completed"}
    calls, writes = [], []
    def call(actor, instruction, args):
        assert actor == "current-caller"
        calls.append((instruction, args))
        if instruction == "GetInputState":
            return {"input_state": state}
        assert instruction == "GetMessage", "Recovery must never submit an input"
        return {"message": message}
    monkeypatch.setattr(isa_client, "call", call)
    monkeypatch.setattr(permission_system, "permitted_ids", lambda actor, *args: [paper_id] if actor == "current-caller" else [])
    if getattr(request, "param", False):
        jobs.paper_state_store.append("deep_read_jobs", original)
        monkeypatch.setattr(jobs.PAPER_STORE, "write_run_record", lambda job: None)
        monkeypatch.setattr(jobs, "_notify_paper_projection", lambda *args, **kwargs: None)
    else:
        monkeypatch.setattr(jobs, "_latest_deep_read_job", lambda *, job_id="", paper_id="": records.get(job_id) if job_id else list(records.values())[-1])
        monkeypatch.setattr(jobs.paper_state_store, "locked", lambda *args: nullcontext())
        monkeypatch.setattr(jobs.paper_state_store, "append", lambda kind, record: records.update({record["job_id"]: deepcopy(record)}))
        monkeypatch.setattr(jobs, "_set_deep_read_job", lambda job_id, patch: records[job_id])
    def metadata(pid, *, sections=None):
        assert sections == [], 'Artifact recovery must not load other sections or recover figures'
        return {"paper": {"id": pid, "title": "Fixture"}}
    monkeypatch.setattr(jobs, "get_paper_detail", metadata)
    monkeypatch.setattr(jobs, "_paper_store_file", lambda *args: tmp_path / "analysis.md")
    monkeypatch.setattr(jobs, "_update_paper_fields", lambda *args: writes.append(args))
    monkeypatch.setattr(paper_projection, "turn", lambda **kwargs: pytest.fail("must not call model"))
    return original, records, payload, message, state, calls, writes, tmp_path
