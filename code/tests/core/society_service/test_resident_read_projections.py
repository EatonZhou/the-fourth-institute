"""Resident read boundaries for Chat and the Lineage canvas.

:module: resident.conversation
:design: decision_71aa039e3211
"""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from management_portal.society_service.lineage import storage
from management_portal.society_service.resident import (
    access, catalog, conversation_stream, directory_domain, protocol, runtime_domain,
    workspace_registration, workspace_storage,
)
from management_portal.society_service.state_store import LineageDataStore
from tests.support.database_test_support import guard_queries
from tests.support.lineage_catalog_test_support import LINEAGE_ID, _lineage_definition, _record


@pytest.mark.parametrize("size", [1, 8])
def test_chat_and_canvas_reads_do_not_assemble_workspaces(tmp_path, monkeypatch, size):
    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    ids = [f"resident_{n:012x}" for n in range(1, size + 1)]
    for rid in ids:
        store.put_resident_record(rid, dict(_record(rid), title="Title " + rid,
            last_token_usage={"input_tokens": 500}, last_model_context_window=1000))
    directory = catalog.ResidentCatalog(tmp_path, store)
    monkeypatch.setattr(catalog, "get_catalog", lambda: directory)
    monkeypatch.setattr(access, "can_manage_resident", lambda record, actor, **kwargs: actor == "sample_admin")
    repository = Mock()
    repository.events_after.return_value = {"events": [], "cursor": 8}
    repository.public_messages_many.return_value = {}
    repository.tool_status_messages.return_value = []
    repository.user_message_counts.side_effect = lambda keys: {key: 4 for key in keys}
    monkeypatch.setattr(conversation_stream, "get_repository", lambda: repository)
    calls = []
    for owner, name in ((workspace_storage, "bindings_for_residents"),
                        (workspace_registration, "registered_paths"),
                        (storage, "lineage_folder_for_project")):
        spy = Mock(wraps=getattr(owner, name))
        monkeypatch.setattr(owner, name, spy)
        calls.append(spy)
    costs = {}
    with store.database.snapshot() as connection:
        statements = []
        guarded = guard_queries(connection, statements=statements)
        monkeypatch.setattr(store.database, "read", lambda: nullcontext(guarded))
        monkeypatch.setattr(store.database, "snapshot", lambda: nullcontext(guarded))

        def measure(name, method, *args):
            statements.clear()
            for spy in calls:
                spy.reset_mock()
            result = method(*args)
            costs[name] = (len(statements), *(spy.call_count for spy in calls))
            return result

        actor = "sample_admin"
        assert measure("events", protocol.get_resident_events, ids[0], actor, 7)["cursor"] == 8
        with pytest.raises(KeyError):
            protocol.get_resident_events(ids[0], "another", 7)
        repository.events_after.assert_called_once()
        assert measure("requests", protocol.list_resident_requests, ids, actor) == []
        assert repository.public_messages_many.call_args.args[0] == ids
        assert measure("counts", directory_domain.get_resident_user_message_counts, ids, actor) == dict.fromkeys(ids, 4)
        pressure = measure("usage", directory_domain.get_resident_context_pressures, ids, actor)
        assert {rid: item["used_percent"] for rid, item in pressure.items()} == dict.fromkeys(ids, 50.0)
        assert directory_domain.get_resident_context_pressures(ids, "another") == {}
        assert protocol.list_resident_requests(ids, "another") == []
        repository.public_messages_many.assert_called_once()
        keys = [(rid, "") for rid in ids]
        assert measure("titles", runtime_domain.resident_title_map, keys) == {key: "Title " + key[0] for key in keys}
        full = measure("detail", directory.get, ids[0])
        assert full["owned_workspace_id"] == _record(ids[0])["owned_workspace_id"]
        assert full["default_cwd"] == _record(ids[0])["default_cwd"]
    for name in ("events", "requests", "counts", "usage", "titles"):
        sql, *paths = costs[name]
        assert sql <= (2 if name in {"events", "requests"} else 1) and not any(paths), costs
