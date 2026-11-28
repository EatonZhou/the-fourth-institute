"""Initial runtime/reporting values commit with the created Resident."""
import pytest
from tests.cases.test_isa_lineage_lifecycle import lineage, future_creation_store, graph
from tests.cases.isa_test_support import ok, run
from tests.cases.resident_execution_test_support import resident_record
from management_portal.society_service import resident_catalog, resident_runtime_domain, resident_domain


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
    from tests.cases.fork_context_test_support import record_session_turn
    record_session_turn(resident_record)
    policy = {'initiative': 'medium', 'quality': 'low'}
    result = resident_domain.create_resident_full_context_fork(resident_record['resident_id'], 'CASE-A',
        settings={'permission_preset': 'ask'}, reporting=policy, defer_backend_start=True)
    record = resident_catalog.get_catalog().get(result['resident_id'])
    assert record['reporting'] == policy
    assert resident_runtime_domain.read_resident_runtime_settings(record)['permission_preset'] == 'ask'

@pytest.mark.parametrize("operation", ["CreateResident", "ForkResident"])
def test_family_membership_commits_with_creation(lineage, monkeypatch, operation):
    from tests.cases.test_isa_lineage_lifecycle import resident
    from tests.cases.fork_context_test_support import record_session_turn
    from management_portal.society_service import resident_intake_domain
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", lambda *a, **k: {})
    source = resident(lineage, "Parent")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [source]})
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
    block = next(item for item in graph(lineage)["function_blocks"] if item["id"] == family["family_id"])
    assert result["resident_id"] in [item["id"] for item in block["elements"]]
    record = resident_catalog.get_catalog().get(result["resident_id"])
    assert record["reporting"] == arguments["reporting"]


@pytest.mark.parametrize("operation", ["CreateResident", "ForkResident"])
def test_family_commit_failure_rolls_back_new_membership(lineage, monkeypatch, operation):
    from tests.cases.test_isa_lineage_lifecycle import resident
    from tests.cases.fork_context_test_support import record_session_turn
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
