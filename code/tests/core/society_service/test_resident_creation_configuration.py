"""Initial runtime/reporting values commit with the created Resident.

:module: resident.identity
"""
import pytest
from tests.support.lineage_lifecycle_test_support import lineage, future_creation_store, graph
from tests.support.isa_test_support import ok, run
from tests.support.resident_execution_test_support import resident_record
from management_portal.society_service.resident import catalog as resident_catalog, runtime_domain as resident_runtime_domain, domain as resident_domain


def test_create_commits_settings_and_reporting(lineage):
    policy = {'initiative': 'low', 'quality': 'high'}
    result = ok('CreateResident', {'lineage_id': lineage, 'title': 'Configured', 'provider': 'codex',
        'settings': {'permission_preset': 'ask'}, 'reporting': policy})
    record = resident_catalog.get_catalog().get(result['resident_id'])
    assert record['reporting'] == policy
    assert resident_runtime_domain.read_resident_runtime_settings(record)['permission_preset'] == 'ask'


def test_invalid_reporting_leaves_no_resident(lineage):
    before = graph(lineage)['nodes']
    result = run('CreateResident', {'lineage_id': lineage, 'title': 'Invalid', 'reporting': {'initiative': 'bad', 'quality': 'high'}})
    assert result.status == 'failed'
    assert graph(lineage)['nodes'] == before


def test_fork_commits_explicit_settings_and_reporting(resident_record):
    from tests.support.fork_context_test_support import record_session_turn
    record_session_turn(resident_record)
    policy = {'initiative': 'medium', 'quality': 'low'}
    result = resident_domain.create_resident_full_context_fork(resident_record['resident_id'], 'CASE-A',
        settings={'permission_preset': 'ask'}, reporting=policy, defer_backend_start=True)
    record = resident_catalog.get_catalog().get(result['resident_id'])
    assert record['reporting'] == policy
    assert resident_runtime_domain.read_resident_runtime_settings(record)['permission_preset'] == 'ask'


def test_fork_inherits_reporting_but_starts_with_empty_work_summary(resident_record):
    from management_portal.society_service.resident import record_domain as resident_record_domain
    from management_portal.society_service.resident_context.store import ResidentContextStore
    from tests.support.fork_context_test_support import record_session_turn
    policy = {"initiative": "high", "quality": "high"}
    record_session_turn(resident_record)
    from management_portal.society_service.resident import reporting as resident_reporting
    current = resident_reporting.read(resident_record["resident_id"], "CASE-A")
    resident_reporting.update(resident_record["resident_id"], "CASE-A", policy, expected_revision=current["reporting_revision"])
    runtime = resident_runtime_domain.read_resident_runtime_settings(resident_record)
    runtime.update(auto_switch_on_quota=True, emergency_switch_on_quota=True)
    resident_runtime_domain.write_resident_runtime_settings(resident_record, runtime)
    resident_record_domain.save_resident_record(resident_record)
    instructions = resident_record_domain.resident_instructions_path(resident_record)
    instructions.parent.mkdir(parents=True, exist_ok=True)
    instructions.write_text("Source instructions", encoding="utf-8")
    summaries = ResidentContextStore()
    source_id = resident_record["resident_id"]
    summaries.write_work_summary(source_id, source_id, {"current_focus": "source-only work"},
        ["covered-source-input"], {}, temporal=True)
    before = summaries.work_summary(source_id)
    result = resident_domain.create_resident_full_context_fork(source_id, 'CASE-A', defer_backend_start=True)
    child = resident_catalog.get_catalog().get(result['resident_id'])
    assert child['reporting'] == policy
    assert summaries.work_summary(child['resident_id'])["summary"] == {}
    assert summaries.work_summary(source_id) == before
    from management_portal.execution.accounts.selection_contract import initial_quota_policy
    child_settings = resident_runtime_domain.read_resident_runtime_settings(child)
    assert {key: child_settings[key] for key in initial_quota_policy()} == initial_quota_policy()
    child_instructions = resident_record_domain.resident_instructions_path(child)
    assert child_instructions.read_text(encoding="utf-8") == "Source instructions"
    instructions.write_text("Later source instructions", encoding="utf-8")
    assert child_instructions.read_text(encoding="utf-8") == "Source instructions"


@pytest.mark.parametrize("operation", ["CreateResident", "ForkResident"])
def test_family_membership_commits_with_creation(lineage, monkeypatch, operation):
    from tests.support.lineage_lifecycle_test_support import resident
    from tests.support.fork_context_test_support import record_session_turn
    from management_portal.society_service.resident import intake_domain as resident_intake_domain
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", lambda *a, **k: {})
    source = resident(lineage, "Parent")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [source]})
    from management_portal.society_service.family import facade
    from management_portal.society_service.database import society_database
    notices = []
    def observe(*args, **kwargs):
        c = society_database()._current_connection()
        notices.append((bool(c and c.in_transaction), kwargs.get("message_id"), args[3]))
    monkeypatch.setattr(facade, "tell_steward", observe)
    arguments = {"lineage_id": lineage, "family_id": family["family_id"],
        "settings": {"permission_preset": "ask"}, "reporting": {"initiative": "low", "quality": "high"}}
    if operation == "CreateResident":
        arguments.update(title="New member", provider="codex")
    else:
        record_session_turn(resident_catalog.get_catalog().get(source))
        arguments.update(source_resident_id=source, title="Fork member")
    reply = run(operation, arguments)
    assert reply.status == "committed", __import__("json").dumps(reply.error, ensure_ascii=False)
    result = reply.result
    block = next(item for item in graph(lineage)["function_blocks"] if item["id"] == family["function_block_id"])
    assert result["resident_id"] in [item["id"] for item in block["elements"]]
    record = resident_catalog.get_catalog().get(result["resident_id"])
    assert record["reporting"] == arguments["reporting"]
    if operation == "CreateResident":
        assert len(notices) == 1
        in_transaction, message_id, content = notices[0]
        assert not in_transaction and message_id.startswith("msg_")
        assert result["resident_id"] in content


@pytest.mark.parametrize("operation", ["CreateResident", "ForkResident"])
def test_family_commit_failure_rolls_back_new_membership(lineage, monkeypatch, operation):
    from tests.support.lineage_lifecycle_test_support import resident
    from tests.support.fork_context_test_support import record_session_turn
    from management_portal.society_service.templates import familize
    from management_portal.society_service.isa import residents
    source = resident(lineage, "Parent")
    if operation == "ForkResident":
        record_session_turn(resident_catalog.get_catalog().get(source))
    before = graph(lineage)["nodes"]
    monkeypatch.setattr(residents, "_family_to_join", lambda *a: "fbi_aaaaaaaaaaaa")
    def fail(*args, **kwargs):
        raise ValueError("injected family failure")
    monkeypatch.setattr(familize, "join_new_resident", fail)
    arguments = {"lineage_id": lineage}
    if operation == "CreateResident":
        arguments.update(title="Rejected member", provider="codex")
    else:
        arguments.update(source_resident_id=source, title="Rejected fork")
    result = run(operation, arguments)
    assert result.status == "failed"
    assert graph(lineage)["nodes"] == before


def test_failed_registration_discards_staged_steward_notice(lineage, monkeypatch):
    from tests.support.lineage_lifecycle_test_support import resident
    from management_portal.society_service import followup_tasks
    from management_portal.society_service.database import society_database
    from management_portal.society_service.family import facade
    from management_portal.society_service.resident import intake_domain
    monkeypatch.setattr(intake_domain, "deliver_resident_message_content", lambda *a, **k: {})
    source = resident(lineage, "Existing")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [source]})
    notices, keys = [], []
    monkeypatch.setattr(facade, "tell_steward", lambda *a, **kw: notices.append(a))
    stage, wake = followup_tasks.stage, followup_tasks.wake

    def track(c, operation, *args, **kwargs):
        key = stage(c, operation, *args, **kwargs)
        if operation == "joined":
            keys.append(key)
        return key

    def interrupt(key):
        wake(key)
        if key in keys:
            raise ValueError("rollback after staging membership notice")

    monkeypatch.setattr(followup_tasks, "stage", track)
    monkeypatch.setattr(followup_tasks, "wake", interrupt)
    result = run("CreateResident", {"lineage_id": lineage, "family_id": family["family_id"],
                                    "title": "Interrupted", "provider": "codex"})
    assert result.status == "failed"
    assert len(keys) == 1 and not notices
    with society_database().read() as c:
        assert not followup_tasks.tasks.store.read_task(c, followup_tasks.KIND, keys[0])
