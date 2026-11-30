"""Shared test fixtures for family continued relay."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from management_portal.society_service.family import facade as family_facade, storage as family_storage; from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import backend as resident_backend, conversation_stream as resident_conversation_stream, intake_domain as resident_intake_domain, record_domain as resident_record_domain
from management_portal.society_service.domain_ports import execution_port
from management_portal.society_service.resident.input_queue_domain import build_message as _message
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.family_quota_test_support import _account
from tests.support.team_workflow_test_support import team  # noqa: F401


def _ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds").replace("+00:00", "Z")


@pytest.fixture
def relay_family(team, monkeypatch):
    """Store a generated Family roster and its real facade registry together."""
    facade = team.source["resident_id"]
    member = team.target["resident_id"]

    def create(title):
        return lineage_resident_nodes.create_lineage_resident(team.lineage_id, {
            "title": title, "backend": "codex", "mode": "new_session",
        }, ACTOR)["resident"]["resident_id"]

    steward, spare = create("Relay steward"), create("Relay spare")
    outer_id, inner_id = "fbi_0123456789ab", "fbi_0123456789ac"
    blocks = [{"id": outer_id, "family": {
        "title": "Relay fixture", "facade": facade, "steward": steward, "members": [member],
    }}]
    store = get_lineage_data_store()

    def persist():
        store.database.write(lambda c: family_storage.store_program(
            c, team.lineage_id, {"function_blocks": blocks}, _ago(0),
        ))

    def nest():
        blocks.append({"id": inner_id, "family": {
            "title": "Inner relay fixture", "facade": member, "members": [spare],
        }})
        persist()

    persist()
    assert set(family_facade.relay_target_ids({"resident_id": facade})) == {member, steward}
    monkeypatch.setattr(resident_intake_domain, "resolve_context_refs", lambda *args, **kwargs: {})
    monkeypatch.setattr(resident_backend, "session_record", lambda _: {})
    for rid, route in ((member, "one"), (steward, "one"), (spare, "two")):
        record = _find_resident(rid)
        record["backend_route_id"] = route
        resident_record_domain.save_resident_record(record, commit_configuration=True)
    accounts = [_account("one", 4), _account("two", 90)]
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    repo = resident_conversation_stream.get_repository()
    original = _message("user", "持续检查权限并修复所有缺陷", ACTOR)
    repo.append_message(facade, original)
    repo.set_input_state(facade, original["message_id"], "queued")
    return SimpleNamespace(facade=facade, member=member, steward=steward, spare=spare,
                           accounts=accounts, message=original["message_id"], nest=nest,
                           inner_id=inner_id)
