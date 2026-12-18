"""Exact reply lookup retains durable Family provenance without scanning history.

:module: platform.core
"""
from tests.support.family_test_support import set_test_members
import pytest

from management_portal.society_service import facade_members
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, record_domain as resident_record_domain
from management_portal.society_service.resident.input_queue_domain import build_message
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.family_test_support import set_role
from tests.support.family_facade_test_support import facade, _register_test_member, MEMBER  # noqa: F401
from tests.support.resident_execution_test_support import input_delivery, resident_record  # noqa: F401


@pytest.mark.parametrize('history', [0, 10000])
def test_selected_replies_read_only_selected_edges(facade, monkeypatch, history):
    """Three independent requests do not load unrelated historical ledger links."""
    import time
    from management_common.postgres.database import PostgresConnection
    _register_test_member(facade, 'worker')
    repo = resident_conversation_stream.get_repository()
    identities, requests = [], []
    for index in range(3):
        outer = build_message('user', 'synthetic', 'CASE-A')
        repo.append_message(facade['resident_id'], outer)
        repo.set_input_state(facade['resident_id'], outer['message_id'], 'queued')
        inner = build_message('user', 'synthetic', 'CASE-A')
        if index:
            inner['business_ref'] = family_facade.relay_mark(facade['resident_id'], outer['message_id'])
        repo.append_message(MEMBER, inner)
        family_facade.complete_relay((facade['resident_id'], outer['message_id']), MEMBER, inner['message_id'])
        reply = build_message('agent', 'synthetic', MEMBER)
        reply['reply_to_message_id'] = inner['message_id']
        repo.append_message(MEMBER, reply)
        identities.append(reply['message_id'])
        requests.append(outer['message_id'])
    store = get_lineage_data_store()
    with store.family_relays.transaction(facade['lineage_id'], facade['resident_id']) as ledger:
        for index in range(history):
            ledger.setdefault('links', {})[f'msg_unrelated_{index}'] = {
                'resident_id': MEMBER, 'message_id': f'msg_other_{index}'}
    queries, edges = [], []
    links_for = store.family_relays.links_for

    def selected(requests_by_facade):
        edges.append({owner: set(ids) for owner, ids in requests_by_facade.items()})
        return links_for(requests_by_facade)

    monkeypatch.setattr(store.family_relays, 'links_for', selected)
    original = PostgresConnection.execute
    def counted(self, statement, parameters=None, **kwargs):
        queries.append(statement)
        return original(self, statement, parameters, **kwargs)
    monkeypatch.setattr(PostgresConnection, 'execute', counted)
    monkeypatch.setattr(family_facade, 'relay_links', lambda *_: pytest.fail('full ledger read'))
    started = time.perf_counter()
    found = family_facade.relayed_replies(facade, identities)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert set(found) == set(identities)
    assert {item['request_message_id'] for item in found.values()} == set(requests)
    assert len(queries) < 100
    # The first input has no relay mark. Its inverse lookup validates the
    # edge already. Only marked requests need the forward batch.
    assert edges == [{facade['resident_id']: set(requests[1:])}]
    print(f'SELECTED_EDGES history={history} selected=3 sql={len(queries)} edge_queries={len(edges)} ms={elapsed_ms:.2f}')


def test_reply_batch_shares_facts_and_revalidates_reassignment(facade, monkeypatch):
    from management_common.postgres.database import PostgresConnection
    _register_test_member(facade, 'worker')
    repo = resident_conversation_stream.get_repository()
    outer = build_message('user', 'synthetic', 'CASE-A')
    repo.append_message(facade['resident_id'], outer)
    repo.set_input_state(facade['resident_id'], outer['message_id'], 'queued')
    inner = build_message('user', 'synthetic', 'CASE-A')
    inner['business_ref'] = family_facade.relay_mark(facade['resident_id'], outer['message_id'])
    repo.append_message(MEMBER, inner)
    family_facade.complete_relay((facade['resident_id'], outer['message_id']), MEMBER, inner['message_id'])
    identities = []
    for _ in range(50):
        message = build_message('agent', 'synthetic', MEMBER)
        message['reply_to_message_id'] = inner['message_id']
        repo.append_message(MEMBER, message)
        identities.append(message['message_id'])
    queries = []
    original = PostgresConnection.execute
    def counted(self, statement, *args, **kwargs):
        queries.append(statement)
        return original(self, statement, *args, **kwargs)
    monkeypatch.setattr(PostgresConnection, 'execute', counted)
    found = family_facade.relayed_replies(facade, identities)
    assert set(found) == set(identities)
    assert {item['worker_id'] for item in found.values()} == {MEMBER}
    assert len(queries) < 100
    store = get_lineage_data_store()
    with store.family_relays.transaction(facade['lineage_id'], facade['resident_id']) as ledger:
        ledger['links'][outer['message_id']]['message_id'] = 'msg_reassigned'
    assert family_facade.relayed_replies(facade, identities) == {}


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("history", [0, 1000])
def test_exact_reply_is_bounded_by_relay_depth(facade, monkeypatch, nested, history):
    _register_test_member(facade, "worker")
    repo = resident_conversation_stream.get_repository()
    outer = build_message("user", "task", "CASE-A")
    repo.append_message(facade["resident_id"], outer)
    repo.set_input_state(facade["resident_id"], outer["message_id"], "queued")
    worker = MEMBER
    if nested:
        set_role(MEMBER, family_id="fbi_exact_reply", actor="CASE-A")
        # The original facade remains the root of this test; its unrelated
        # direct-role metadata is immaterial to a persisted nested relay.
        inner = build_message("user", "task", "CASE-A")
        inner["business_ref"] = family_facade.relay_mark(facade["resident_id"], outer["message_id"])
        repo.append_message(MEMBER, inner)
        repo.set_input_state(MEMBER, inner["message_id"], "queued")
        family_facade.complete_relay((facade["resident_id"], outer["message_id"]), MEMBER, inner["message_id"])
        worker = "resident_cccccccccccc"
        from tests.support.society_service_test_support import publish_registered_lineage_members
        store = get_lineage_data_store()
        lineage = store.lineage_definition(facade["lineage_id"])
        publish_registered_lineage_members({**lineage, "nodes": [{"id": worker, "title": "nested worker"}]}, actor="CASE-A")
        set_test_members(MEMBER, [worker])
        source = (MEMBER, inner["message_id"])
    else:
        source = (facade["resident_id"], outer["message_id"])
    request = build_message("user", "task", "CASE-A")
    request["business_ref"] = family_facade.relay_mark(*source)
    repo.append_message(worker, request)
    family_facade.complete_relay(source, worker, request["message_id"])
    answer = build_message("agent", "answer", worker)
    answer["reply_to_message_id"] = request["message_id"]
    repo.append_message(worker, answer)
    store = get_lineage_data_store()
    with store.family_relays.transaction(facade["lineage_id"], facade["resident_id"]) as ledger:
        for i in range(history):
            ledger.setdefault("links", {})[f"msg_history_{i}"] = {"resident_id": worker, "message_id": f"msg_other_{i}"}
    reads = []
    original = store.resident_identity_records

    def thin(identities):
        batch = list(identities)
        reads.append(batch)
        return original(batch)

    monkeypatch.setattr(store, "resident_identity_records", thin)
    monkeypatch.setattr(resident_record_domain, "find_resident_for_admission", lambda *_: pytest.fail("single identity"))
    monkeypatch.setattr(resident_record_domain, "find_resident", lambda *_: pytest.fail("full hydration"))
    monkeypatch.setattr(family_facade, "relay_links", lambda *_: pytest.fail("historical ledger walk"))
    found = family_facade.relayed_reply(facade, answer["message_id"])
    assert found["worker_id"] == worker
    assert found["request_message_id"] == outer["message_id"]
    assert found["member_id"] == MEMBER
    assert found["via"] == ([MEMBER] if nested else [])
    assert reads == ([[MEMBER]] if nested else []) + [[facade["resident_id"]]]


def test_exact_identity_is_candidate_not_a_relay_entitlement(facade):
    _register_test_member(facade, "worker")
    repo = resident_conversation_stream.get_repository()
    request = build_message("user", "unrelated", "CASE-A")
    # A forged mark without the facade's durable accepted edge grants nothing.
    request["business_ref"] = family_facade.relay_mark(facade["resident_id"], "msg_forged")
    repo.append_message(MEMBER, request)
    answer = build_message("agent", "not a Family answer", MEMBER)
    answer["reply_to_message_id"] = request["message_id"]
    repo.append_message(MEMBER, answer)
    assert repo.agent_data.message_agent_ids_many([answer["message_id"]])[answer["message_id"]] == [MEMBER]
    assert family_facade.relayed_reply(facade, answer["message_id"]) is None
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    get_agent_data_store().clear_chat(MEMBER, actor_ref="CASE-A")
    assert family_facade.relayed_reply(facade, answer["message_id"]) is None


@pytest.mark.parametrize('nested', [False, True])
def test_legacy_lookup_limits_holders_to_selected_reply_inputs(facade, monkeypatch, nested):
    """An unmarked historical input cannot establish a relay source or trigger a ledger scan."""
    _register_test_member(facade, 'worker')
    repo = resident_conversation_stream.get_repository()
    worker = MEMBER
    if nested:
        set_role(MEMBER, family_id='fbi_legacy_reply', actor='CASE-A')
        from tests.support.society_service_test_support import publish_registered_lineage_members
        worker = 'resident_cccccccccccc'
        store = get_lineage_data_store()
        lineage = store.lineage_definition(facade['lineage_id'])
        publish_registered_lineage_members({**lineage, 'nodes': [{'id': worker, 'title': 'legacy worker'}]}, actor='CASE-A')
        set_test_members(MEMBER, [worker])
        inner = build_message('user', 'inner', 'CASE-A')
        repo.append_message(MEMBER, inner)
    request = build_message('user', 'legacy input without mark', 'CASE-A')
    repo.append_message(worker, request)
    reply = build_message('agent', 'legacy answer', worker)
    reply['reply_to_message_id'] = request['message_id']
    repo.append_message(worker, reply)
    store = get_lineage_data_store()
    with store.family_relays.transaction(facade['lineage_id'], facade['resident_id']) as ledger:
        ledger['links'] = {
            **{f'unrelated-{i}': {'resident_id': f'resident_{i:012x}', 'message_id': f'input-{i}'} for i in range(100)},
            **{f'old-{i}': {'resident_id': worker, 'message_id': f'old-input-{i}'} for i in range(1000)},
            'original': {'resident_id': MEMBER, 'message_id': inner['message_id'] if nested else request['message_id']},
        }
    if nested:
        with store.family_relays.transaction(facade['lineage_id'], MEMBER) as ledger:
            ledger['links'] = {inner['message_id']: {'resident_id': worker, 'message_id': request['message_id']}}
    requested = []
    original = store.family_relays.links_for

    def selected(inputs):
        requested.extend(inputs)
        return original(inputs)

    monkeypatch.setattr(store.family_relays, "links_for", selected)
    roster_reads = []
    read_many = facade_members.read_many

    def count_rosters(connection, ids):
        roster_reads.append(tuple(ids))
        return read_many(connection, ids)

    monkeypatch.setattr(facade_members, "read_many", count_rosters)
    found = family_facade.relayed_reply(facade, reply['message_id'])
    assert found is None
    assert not requested
    assert not any(MEMBER in ids for ids in roster_reads)
    with store.family_relays.transaction(facade['lineage_id'], facade['resident_id']) as ledger:
        ledger['links']['original']['message_id'] = 'reassigned'
    assert family_facade.relayed_reply(facade, reply['message_id']) is None
