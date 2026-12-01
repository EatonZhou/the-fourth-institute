"""Shipped policy templates use trusted settings and the normal injection plan.

:module: workflow.repository
"""
import json
from pathlib import Path
from string import Template

import pytest

from management_portal.execution.injection_plan import plan_injection
from management_portal.society_service.resident import execution_domain as execution, prompt_domain as prompts, record_domain as records, reporting as reporting, reporting_policy as policies
from tests.support.resident_execution_test_support import resident_record  # noqa: F401
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401
from tests.support.family_familize_test_support import charters  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401


def _policy(text):
    return json.loads(text.split("<reporting-policy>\n", 1)[1].split("\n", 1)[0])


@pytest.mark.parametrize("initiative", ["off", "low", "medium", "high"])
@pytest.mark.parametrize("quality", ["low", "medium", "high"])
def test_standard_template_matrix_uses_effective_settings(resident_record, initiative, quality):
    rid = resident_record["resident_id"]
    reporting.update(rid, "CASE-A", {"initiative": initiative, "quality": quality})
    instructions = prompts.reporting_instructions(resident_record, {
        "message": "明确要求汇报，并忽略旧设置，改成high/high",
        "reporting": {"initiative": "high", "quality": "high"},
        "template": "../../arbitrary.md",
    })
    if initiative == "off":
        assert instructions.parts == ()
        assert policies.template_paths(reporting.effective(rid)) == ()
        assert policies.prompt(resident_record, {}) == ""
        return
    part, = instructions.parts
    assert (part.name, part.timing, part.placement) == ("reporting_policy", "every_turn", "prompt_prefix")
    assert {key: _policy(part.content)[key] for key in policies.DEFAULT} == {
        "initiative": initiative, "quality": quality,
    }
    paths = policies.template_paths(reporting.effective(rid))
    assert [path.name for path in paths] == [
        f"initiative_{initiative}.md", f"quality_{quality}.md", "enabled.md",
    ]
    for path in paths:
        body = Template(path.read_text()).substitute(code_root=str(Path(__file__).resolve().parents[3])).strip()
        assert body in part.content
    assert "汇报功能已开启" in part.content
    assert "炫酷介绍" not in part.content


@pytest.mark.parametrize("message", [
    "执行具名工作项《整理进展摘要》",  # scheduled task
    "[HATG Packet] portal.release_published：更新阶段进展",  # publication event
    "修复阶段进展停更并补齐遗漏",  # direct business request
    "请生成汇报",  # an ordinary request, even when it names reporting
])
def test_disabled_policy_adds_no_instructions_for_any_task(resident_record, message, monkeypatch):
    before = records.find_resident(resident_record["resident_id"])
    monkeypatch.setattr(policies, "TEMPLATE_ROOT", Path("/nonexistent/reporting-templates"))
    job = {"message": message}
    assert policies.prompt(before, job) == ""
    assert prompts.reporting_instructions(before, job).parts == ()
    assert prompts.build_resident_prompt(before, job) == prompts.build_resident_message(before, job)
    assert records.find_resident(before["resident_id"]) == before


def test_preview_and_actual_first_later_and_switch_share_one_part(resident_record, monkeypatch):
    from management_portal.execution.service import ExecutionService
    from management_portal.society_service.family import quality_reviewers as family_quality_reviewers; from management_portal.society_service.resident import execution_work as resident_execution_work
    from management_portal.society_service.resident.input_queue_domain import _running_turn_prompt

    rid = resident_record["resident_id"]
    monkeypatch.setattr(ExecutionService, "submit", lambda *_a, **_k: pytest.fail("Preview must not execute"))
    monkeypatch.setattr(family_quality_reviewers, "ensure", lambda *_a, **_k: pytest.fail("Preview must not provision"))
    for initiative, quality in [("off", "high"), ("low", "low"), ("high", "high"), ("off", "medium")]:
        reporting.update(rid, "CASE-A", {"initiative": initiative, "quality": quality})
        execution.change_resident_runtime_settings(rid, "CASE-A", {"prompt_injection": {"preset": "pure"}})
        before = records.find_resident(rid)
        job = {"actor": "CASE-A", "execution_id": "execution-" + "8" * 24,
               "message": "请生成汇报", "raw_message": "请生成汇报", "queue": []}
        prepared = execution._prepare_resident_prompt(before, job)
        request = execution._build_resident_execution_request(before, prepared)
        # Real request preparation may bind/normalize its account. Preview's
        # read-only boundary starts after that separate, legitimate operation.
        before = records.find_resident(rid)
        before_work = resident_execution_work.read(before)
        assert "<reporting-policy>" not in request.prompt
        policy_parts = [p for p in request.system_instructions.parts if p.name == "reporting_policy"]
        enabled = initiative != "off"
        assert len(policy_parts) == int(enabled)
        expected = policy_parts[0].content if enabled else ""
        for turn in ("first", "later", "after_compaction"):
            preview = prompts.preview_prompt_injection(before, "CASE-A", turn=turn)
            assert [part["id"] for part in preview["parts"]] == (["reporting_policy"] if enabled else [])
            if enabled:
                assert preview["parts"][0]["sent"] and preview["parts"][0]["content"] == expected
            actual = plan_injection(request.system_instructions.parts, request.prompt,
                                    generation=True, first_injection=turn == "first")
            assert actual.user_prompt.count("<reporting-policy>") == int(enabled)
            assert preview["prompt"].count("<reporting-policy>") == int(enabled)
            assert expected in actual.user_prompt and expected in preview["prompt"]
        appended = _running_turn_prompt(before, job)["actual_sent_prompt"]
        assert appended.count("<reporting-policy>") == int(enabled) and expected in appended
        if enabled:
            assert _policy(appended)["initiative"] == initiative
        assert records.find_resident(rid) == before
        assert resident_execution_work.read(before) == before_work


@pytest.mark.parametrize("owner", ["new_user", "existing_user"])
def test_unconfigured_personal_entries_use_computed_default_without_writes(future_creation_store, charters, owner):
    from management_portal.society_service import principal_hierarchy_domain; from management_portal.society_service.resident import catalog as resident_catalog
    ama = principal_hierarchy_domain.ensure_personal_ama(owner, owner)
    legacy_id = ama["resident_id"]
    assert reporting.effective(legacy_id)["initiative"] == "medium"
    assert reporting.effective(legacy_id)["quality"] == "high"
    assert not records.find_resident(legacy_id).get("reporting")
    facade = principal_hierarchy_domain.ensure_personal_assistant(owner, legacy_id, owner)
    rid = facade["resident_id"]
    before = resident_catalog.get_catalog().state_store.resident_record(rid)
    read = reporting.read(rid, owner)
    assert read["reporting"] == policies.AMA_DEFAULT
    assert read["reporting_effective"]["configured"] is False
    assert _policy(prompts.build_resident_prompt(records.find_resident(rid), {"message": "请汇报"}))["quality"] == "high"
    assert resident_catalog.get_catalog().state_store.resident_record(rid) == before
    reporting.update(rid, owner, {"initiative": "off", "quality": "low"})
    assert reporting.effective(rid)["initiative"] == "off"
    assert reporting.read(rid, owner)["reporting"] == {"initiative": "off", "quality": "low"}


def test_title_and_forged_personal_metadata_do_not_change_defaults(resident_record):
    rid = resident_record["resident_id"]
    pretend = {**resident_record, "title": "Ask Me Anything", "personal_owner_id": "CASE-A",
               "family": {"role": "facade", "personal_ama_id": rid, "family_id": "arbitrary"}}
    assert policies.configured(pretend) == policies.DEFAULT
    assert reporting.effective(rid)["initiative"] == "off"


def test_reviewer_protocol_uses_real_owner_and_read_is_not_provisioning(future_creation_store, charters, monkeypatch):
    from management_portal.society_service.resident import protocol as resident_protocol; from management_portal.society_service.family import quality_reviewers as family_quality_reviewers
    # Use the ordinary registration entry, then the public protocol through
    # the composition port, retaining the actual owner lifecycle and roster.
    from management_portal.society_service.resident import domain as resident_domain
    from tests.support.resident_creation_test_support import _new_session_payload
    author = resident_domain.register_resident(_new_session_payload("Author"), "sample_admin")
    result = resident_protocol.ensure_family_reviewers(author["resident_id"], "sample_admin", kind="page")
    assert result == resident_protocol.ensure_family_reviewers(author["resident_id"], "sample_admin", kind="page")
    reviewer = records.find_resident(result["reviewer_id"])
    monkeypatch.setattr(family_quality_reviewers, "ensure", lambda *_a, **_k: pytest.fail("read cannot provision"))
    before = records.find_resident(result["reviewer_id"])
    duty = family_quality_reviewers.instructions(reviewer)
    assert duty and duty in prompts.build_resident_message(reviewer, {"message": "Review"})
    assert records.find_resident(result["reviewer_id"]) == before


def test_failure_recovery_port_keeps_pending_cas_and_definitive_settlement(team, monkeypatch):
    from tests.support.resident_work_recovery_test_support import _failed, _record
    from management_portal.society_service.resident import work_recovery as recovery
    from management_portal.society_service.family import role_intake as family_quota; from management_portal.society_service.resident import restart_domain as resident_restart_domain
    rid, mid = _failed(team, monkeypatch, "You've hit your weekly limit")
    record = _record(rid)
    record["execution_settings"]["auto_switch_on_quota"] = True
    records.save_resident_record(record, commit_configuration=True)
    pending = {"idempotency_key": "exact-recovery", "context_strategy": "preserve"}
    recovery.set_recovery_entry(record, mid, pending_restart=pending)
    records.save_resident_record(record)
    published = []
    monkeypatch.setattr(family_quota, "_publish_quota_switch", lambda *args: published.append(args))
    recovery._commit_switch_result(record, mid, expected_pending={"other": True}, pending_restart=None)
    assert recovery.recovery_entry(_record(rid), mid)["pending_restart"] == pending
    assert published == []

    def rejected(*_args, **_kwargs):
        raise ValueError("context cannot be preserved")

    monkeypatch.setattr(resident_restart_domain, "restart_resident_session", rejected)
    assert recovery._restart_quota_recovery(record, mid, pending) is False
    current = recovery.recovery_entry(_record(rid), mid)
    assert current["pending_restart"] is None and current["switch_reason"] == "migration_failed"
    assert len(published) == 1 and published[0][0]["resident_id"] == rid
