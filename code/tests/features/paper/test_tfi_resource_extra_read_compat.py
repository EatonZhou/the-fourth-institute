"""Paper readers use current fields. Repo checks retain authentication and encryption.

:design: decision_15aab18c0ab3

:module: resource.service
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from management_portal.features.paper import collection_jobs as paper_collection_jobs, collector as paper_collector, figure_jobs as paper_figure_jobs, projection as paper_projection, reading_jobs as paper_reading_jobs, store as paper_store, summaries as paper_summaries
from management_portal.resources.git import credentials_backend as credentials


PAPER_ID = "paper_0123456789ab"
FIGURE_ID = "fig-001"


def bad_tags(suffix, version):
    return [None, {}, [], 7, True, f"tfi.{suffix}.v999", f"archive.{suffix}.v999", f"archive.{suffix}.v{version}",
            f"tfi.unrelated.v{version}", f"vendor.{suffix}.v{version}",
            f" tfi.{suffix}.v{version}", f"archive.{suffix}.v{version} "]


def file_state(path):
    content = path.read_bytes()
    return content, hashlib.sha256(content).hexdigest(), path.stat().st_mtime_ns


def forbid_write(*args, **kwargs):
    raise AssertionError("format read must not write back")


@pytest.fixture
def figure_reader(tmp_path, monkeypatch):
    analysis = tmp_path / "analysis.md"
    analysis.write_text("# Original analysis\n")
    image = tmp_path / "figure.png"
    image.write_bytes(b"isolated image path; no model invocation")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"isolated PDF path; no model invocation")
    paper = {"id": PAPER_ID, "title": "Existing paper", "pdf_path": str(pdf)}
    figure = {"figure_id": FIGURE_ID, "caption": "Existing caption"}
    monkeypatch.setattr(paper_figure_jobs, "_paper_store_file", lambda *args: analysis)
    monkeypatch.setattr(paper_figure_jobs, "_safe_file_path", lambda value: pdf)
    monkeypatch.setattr(paper_figure_jobs, "_figure_image_path", lambda *args: image)
    monkeypatch.setattr(paper_store, "atomic_replace_json", forbid_write)
    monkeypatch.setattr(paper_summaries, "atomic_replace_json", paper_store.atomic_replace_json)
    monkeypatch.setattr(paper_figure_jobs, "atomic_replace_json", paper_store.atomic_replace_json)
    monkeypatch.setattr(paper_reading_jobs, "atomic_replace_json", paper_store.atomic_replace_json)
    usage = {"source": "isolated response fixture"}

    def read(payload):
        before = {p: file_state(p) for p in (analysis, image, pdf)}
        inputs = copy.deepcopy((paper, figure, payload))
        raw = json.dumps(payload, ensure_ascii=False)
        monkeypatch.setattr(paper_figure_jobs, "_run_figure_resident", lambda *a, **k: (raw, usage))
        try:
            return paper_figure_jobs._generate_figure_explanation(paper, figure)
        finally:
            assert (paper, figure, payload) == inputs
            assert {p: file_state(p) for p in before} == before
    return read, usage


def figure_result(tag):
    return {"schema": tag, "paper_id": PAPER_ID, "figure_id": FIGURE_ID,
            "status": "generated", "explanation": "  ## Original explanation\n", "error": ""}


def test_figure_result_alias_keeps_content_usage_and_files(figure_reader):
    """规范标签的图表解读结果按原内容与用量读出，不改动输入和文件"""
    read, usage = figure_reader
    assert read(figure_result("tfi.paper.figure-explanation.result.v1")) == (
        "## Original explanation", usage)


def test_figure_reader_uses_fields_and_keeps_identity_and_status_checks(figure_reader):
    read, usage = figure_reader
    for tag in ("different-format-label", None):
        assert read(figure_result(tag)) == ("## Original explanation", usage)
    valid = figure_result("tfi.paper.figure-explanation.result.v1")
    for patch in ({"paper_id": "paper_ffffffffffff"}, {"figure_id": "fig-002"}):
        with pytest.raises(ValueError, match="identity mismatch"):
            read({**valid, **patch})
    with pytest.raises(RuntimeError, match="generation failed"):
        read({**valid, "status": "error", "error": "fixture failure"})
    with pytest.raises(ValueError, match="successful generated artifact"):
        read({**valid, "explanation": ""})


def collector_case(tag):
    job = {"job_id": "isolated-collector", "max_papers": 1, "created_at": 100}
    papers = [{"id": PAPER_ID, "title": "Original paper", "created_at": 50}]
    payload = {"schema": tag, "job_id": job["job_id"], "status": "completed",
               "papers": [{"paper_id": PAPER_ID, "action": "existing"}], "summary": "Original summary", "error": ""}
    return job, papers, payload


def test_collector_result_alias_keeps_raw_payload_and_verified_results():
    """规范标签的论文收集结果保留原始载荷，只返回已核实的论文，不改动输入"""
    job, papers, payload = collector_case("tfi.paper.collector.result.v1")
    original = copy.deepcopy((job, papers, payload))
    parsed, results, registered = paper_collector._validate_result(json.dumps(payload), job, {PAPER_ID}, papers)
    assert parsed == payload
    assert results == [{"paper_id": PAPER_ID, "title": "Original paper", "rank": 1, "action": "existing"}]
    assert registered == 0
    assert (job, papers, payload) == original


def test_collector_result_keeps_job_identity_and_proof():
    job, papers, payload = collector_case("tfi.paper.collector.result.v1")
    with pytest.raises(ValueError, match="job identity mismatch"):
        paper_collector._validate_result(json.dumps({**payload, "job_id": "different"}), job, {PAPER_ID}, papers)
    with pytest.raises(PermissionError, match="currently authorized"):
        paper_collector._validate_result(json.dumps(payload), job, {PAPER_ID}, [])
    for label in ({}, {"schema": "different-format-label"}):
        raw = {key: value for key, value in payload.items() if key != "schema"}
        parsed, results, registered = paper_collector._validate_result(json.dumps({**raw, **label}), job, {PAPER_ID}, papers)
        assert parsed == {**raw, **label}
        assert results[0]["paper_id"] == PAPER_ID and registered == 0
    forged = {**payload, "papers": [{"paper_id": PAPER_ID, "action": "registered"}]}
    with pytest.raises(ValueError, match="pre-existing paper"):
        paper_collector._validate_result(json.dumps(forged), job, {PAPER_ID}, papers)


def test_collector_contract_alias_still_requires_real_request_identity(monkeypatch):
    """规范收集合同的任务仍须带原始认证身份才能运行，被拒时不改动任务"""
    job = {"collector_contract": "tfi.paper.collector.v2", "created_by": "fixture-user"}
    before = copy.deepcopy(job)
    backend = SimpleNamespace(_paper_collection_job_by_id=lambda job_id: job)
    monkeypatch.setattr(paper_collector, "current_operation_identity", lambda: None)
    with pytest.raises(PermissionError, match="original authenticated"):
        paper_collector.run("isolated-job", backend=backend)
    assert job == before


def test_collection_start_contract_keeps_real_identity_guard(monkeypatch):
    """启动规范合同的收集任务前核对原始认证身份，缺失时不启动也不写任务"""
    from management_portal.resources import business_tasks

    monkeypatch.setattr(business_tasks, "start", forbid_write)
    monkeypatch.setattr(paper_collection_jobs, "_set_paper_collection_job", forbid_write)
    monkeypatch.setattr(paper_collector, "current_operation_identity", lambda: None)
    job = {"collector_contract": "tfi.paper.collector.v2", "created_by": "fixture-user"}
    before = copy.deepcopy(job)
    with pytest.raises(PermissionError, match="original authenticated"):
        paper_collection_jobs._start_paper_collection_task(job)
    assert job == before


@pytest.fixture
def recovery_reader(monkeypatch):
    from management_portal.resources import business_tasks

    job = {"job_id": "isolated-job", "created_by": "fixture-user", "status": "running",
           "collector_contract": "tfi.paper.collector.v2", "max_papers": 1, "direction": "bounded fixture"}
    current = {**job, "existing_paper_ids": [], "process_owner": {"pid": "isolated-other-owner"},
               "invocation": {"schema": "tfi.paper-resident-input.v1",
                              "resident_id": "resident_0123456789ab", "lineage_id": "lineage_0123456789ab",
                              "input_message_id": "msg_confirmed", "input_identity_status": "delivered"}}
    calls = []
    identity = SimpleNamespace(principal=SimpleNamespace(kind="user", id="fixture-user"))
    monkeypatch.setattr(paper_collector, "current_operation_identity", lambda: identity)
    monkeypatch.setattr(paper_collection_jobs.paper_state_store, "locked", lambda *a: nullcontext())
    monkeypatch.setattr(paper_collection_jobs.paper_state_store, "get", lambda *a: (calls.append("read"), current)[1])
    monkeypatch.setattr(paper_collection_jobs.paper_state_store, "merge", forbid_write)
    monkeypatch.setattr(paper_collection_jobs, "_start_paper_collection_task", forbid_write)
    monkeypatch.setattr(business_tasks, "is_active", lambda *a: False)
    monkeypatch.setattr(business_tasks, "process_identity", lambda: {"pid": "isolated-here"})
    monkeypatch.setattr(business_tasks, "process_is_alive", lambda owner: (calls.append("confirmed-owner"), True)[1])
    original_receipt = paper_projection.input_receipt

    def receipt(value):
        calls.append("receipt")
        return original_receipt(value)

    monkeypatch.setattr(paper_projection, "input_receipt", receipt)

    def read(actor="fixture-user"):
        before = copy.deepcopy((job, current))
        calls.clear()
        try:
            return paper_collection_jobs._recover_paper_collection_job(job, actor)
        finally:
            assert (job, current) == before

    return job, current, calls, read


def test_collection_recovery_checks_original_input_independently_of_labels(recovery_reader):
    """恢复采用加锁读取的任务记录，并核对原输入回执与进程归属"""
    job, current, calls, read = recovery_reader
    del job["collector_contract"]
    current["collector_contract"] = "different-format-label"
    del current["invocation"]["schema"]
    assert read() is current
    assert calls == ["read", "receipt", "confirmed-owner"]


def test_collection_recovery_retains_identity_state_and_confirmed_input_guards(recovery_reader, monkeypatch):
    """收集任务恢复保留创建者、删除与状态检查，输入未确认或回执不完整时不接管，没有认证身份时不读取"""
    job, current, calls, read = recovery_reader
    job["collector_contract"] = current["collector_contract"] = "tfi.paper.collector.v2"
    baseline = copy.deepcopy((job, current))
    for row, expected_calls in ((job, []), (current, ["read"])):
        for field, value in (("created_by", "another-user"), ("deleted", True), ("status", "done")):
            row[field] = value
            assert read() is (job if row is job else current)
            assert calls == expected_calls
            job.clear()
            job.update(copy.deepcopy(baseline[0]))
            current.clear()
            current.update(copy.deepcopy(baseline[1]))
    for patch in ({"input_identity_status": "unconfirmed"}, {"input_message_id": ""},
                  {"resident_id": ""}, {"lineage_id": ""}, {"input_message_id": None}):
        current["invocation"] = {**baseline[1]["invocation"], **patch}
        assert read() is current
        assert calls == ["read", "receipt"]
    current["invocation"] = baseline[1]["invocation"]
    monkeypatch.setattr(paper_collector, "current_operation_identity", lambda: None)
    assert read() is job
    assert calls == []


def test_input_receipt_alias_keeps_input_identity_and_original_dictionary():
    """规范标签的 Paper 输入回执投影出完整输入身份，缺少输入消息时标为未确认，不改动原字典"""
    raw = {"schema": "tfi.paper-resident-input.v1", "resident_id": "resident_0123456789ab",
           "lineage_id": "lineage_0123456789ab", "requested_message_id": "msg_original",
           "input_message_id": "msg_confirmed", "reply_message_ids": ["msg_reply", ""]}
    original = copy.deepcopy(raw)
    expected = {"schema": "tfi.paper-resident-input.v1", "resident_id": "resident_0123456789ab",
                "lineage_id": "lineage_0123456789ab", "requested_message_id": "msg_original",
                "input_message_id": "msg_confirmed", "reply_message_ids": ["msg_reply"],
                "event_id": "", "event_source_id": "", "effect_id": "", "trigger_path_id": "",
                "planned_message_id": "", "usage_message_id": "", "input_identity_status": "delivered",
                "instruction_id": "", "instruction": "", "idempotency_key": "", "request_id": ""}
    assert paper_projection.input_receipt(raw) == expected
    assert raw == original
    unconfirmed = {**raw, "input_message_id": ""}
    assert paper_projection.input_receipt(unconfirmed)["input_identity_status"] == "unconfirmed"
    assert unconfirmed["input_message_id"] == ""


def test_input_receipt_rejects_missing_fields_without_changing_input():
    for tag in bad_tags("paper-resident-input", 1):
        receipt = {"schema": tag}
        original = copy.deepcopy(receipt)
        with pytest.raises(paper_projection.PaperInputIdentityError, match="receipt fields"):
            paper_projection.input_receipt(receipt)
        assert receipt == original


def encrypted_fixture(tmp_path, tag):
    # Synthetic material only; never use a deployed key or real credential.
    cipher = Fernet(Fernet.generate_key())
    record = {"schema": tag, "actor": "fixture-user", "credential_id": "gitcred-fixture",
              "protocol": "https", "host": "fixture.invalid", "username": "fixture",
              "auth_type": "token", "status": "active",
              "secret": "synthetic-test-only-secret", "updated_at": "2026-10-19T00:00:00Z"}
    plaintext = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
    path = tmp_path / "gitcred-fixture.credential"
    path.write_bytes(cipher.encrypt(plaintext))
    path.chmod(0o600)
    return path, cipher, record, plaintext


@pytest.fixture
def no_credential_writes(monkeypatch):
    monkeypatch.setattr(credentials, "_write_record", forbid_write)
    monkeypatch.setattr(credentials, "_atomic_write", forbid_write)


def test_encrypted_record_alias_keeps_authenticated_plaintext_and_token(tmp_path, no_credential_writes):
    """规范标签的加密 Git 凭据按认证后的明文读出，不重写密文文件"""
    path, cipher, record, plaintext = encrypted_fixture(tmp_path, "tfi.repo-git-credential.v1")
    before = file_state(path)
    assert credentials._read_record(path, cipher) == record
    assert file_state(path) == before
    assert cipher.decrypt(path.read_bytes()) == plaintext


def test_encrypted_record_format_labels_do_not_replace_structure_validation(tmp_path, no_credential_writes):
    for tag in bad_tags("repo-git-credential", 1):
        path, cipher, record, plaintext = encrypted_fixture(tmp_path, tag)
        before = file_state(path)
        assert credentials._read_record(path, cipher) == record
        assert file_state(path) == before
        assert cipher.decrypt(path.read_bytes()) == plaintext
    for field, value in (("protocol", None), ("secret", []), ("auth_type", "unknown"),
                         ("status", "unknown"), ("credential_id", "gitcred-other")):
        path, cipher, record, _ = encrypted_fixture(tmp_path, "tfi.repo-git-credential.v1")
        record[field] = value
        token = cipher.encrypt(json.dumps(record).encode())
        path.write_bytes(token)
        before = file_state(path)
        with pytest.raises(credentials.RepoCredentialStoreError, match="invalid structure") as error:
            credentials._read_record(path, cipher)
        assert "synthetic-test-only-secret" not in str(error.value)
        assert file_state(path) == before
        assert path.read_bytes() == token


@pytest.mark.parametrize("defect", ["tampered", "wrong-key", "permissions"])
def test_schema_alias_never_bypasses_crypto_or_private_file_checks(tmp_path, no_credential_writes, defect):
    """规范标签不能绕过加密认证与私有文件检查：篡改、密钥错误或权限过宽都拒绝读取"""
    path, cipher, _, _ = encrypted_fixture(tmp_path, "tfi.repo-git-credential.v1")
    error = "cannot be decrypted"
    if defect == "tampered":
        token = bytearray(base64.urlsafe_b64decode(path.read_bytes()))
        token[-1] ^= 1  # Break Fernet authentication, not its JSON schema.
        path.write_bytes(base64.urlsafe_b64encode(token))
    elif defect == "wrong-key":
        cipher = Fernet(Fernet.generate_key())
    else:
        path.chmod(0o644)
        error = "permissions are unsafe"
    before = file_state(path)
    with pytest.raises(credentials.RepoCredentialStoreError, match=error):
        credentials._read_record(path, cipher)
    assert file_state(path) == before
