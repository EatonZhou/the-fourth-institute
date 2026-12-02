"""Shared test fixtures for resident conversation performance."""

from __future__ import annotations
import json
import time
from contextlib import contextmanager
import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service import invariant_locks
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore
from tests.support.database_test_support import guard_queries
from tests.support.society_service_test_support import publish_registered_lineage_members


A = "resident_111111111111"


B = "resident_222222222222"


EMPTY = "resident_333333333333"


@pytest.fixture
def history_repository(tmp_path, monkeypatch, request):
    from tests.support.execution_layer_test_support import bind_test_execution_owner
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path)
    repository = ResidentConversationRepository(
        LineageDataStore(),
        AgentDataStore(),
    )
    lineage_id = "lineage_111111111111"
    repository.state_store.put_lineage_definition(
        lineage_id,
        {"lineage_id": lineage_id, "nodes": [], "edges": []},
        {},
    )
    publish_registered_lineage_members({
        "lineage_id": lineage_id,
        "nodes": [{"id": resident_id, "title": resident_id} for resident_id in (A, B, EMPTY)],
    })
    with repository.state_store.database.transaction() as connection:
        for resident_id in (A, B):
            repository.events.ensure_conversation(connection, resident_id)
        connection.executemany(
            'INSERT INTO conversation_input_states VALUES (%s, %s, %s, %s, %s)',
            (
                (A, f"old_{index:06d}", ("completed", "failed", "cancelled")[index % 3],
                 '{}', '2026-09-01T00:00:00Z')
                for index in range(40000)
            ),
        )
        connection.executemany(
            'INSERT INTO conversation_input_states VALUES (%s, %s, %s, %s, %s)',
            [
                (A, 'queued', 'queued', '{}', '2026-09-06T00:00:00Z'),
                (A, 'running', 'running', '{}', '2026-09-06T00:00:00Z'),
                (A, 'visible', 'failed', '{"message":"test failure"}', '2026-09-06T00:00:01Z'),
                (B, 'visible', 'completed', '{}', '2026-09-06T00:00:02Z'),
            ],
        )
    # A finished input's reply is the trace's message answering it.
    for message in (
        {"message_id": "reply_active", "role": "agent", "reply_to_message_id": "running",
         "content_parts": [{"type": "text", "text": "working"}]},
        {"message_id": "reply_final", "role": "system", "reply_to_message_id": "visible",
         "content_parts": [{"type": "text", "text": "failed"}]},
    ):
        repository.append_message(A, message)
    yield repository
    repository.state_store.database.close()
    repository.agent_data.database.close()


@contextmanager
def query_work(repository, monkeypatch):
    original_read = repository.state_store.database.read
    work = {"query_count": 0, "conversation_input_queries": []}
    statements = []

    @contextmanager
    def measured_read():
        with original_read() as connection:
            yield guard_queries(connection, statements=statements)

    monkeypatch.setattr(repository.state_store.database, "read", measured_read)
    start = time.perf_counter()
    try:
        yield work
    finally:
        work["query_count"] = len(statements)
        work["conversation_input_queries"] = [
            statement for statement in statements
            if "conversation_input_states" in statement
        ]
        work["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
        print(json.dumps({
            "query_count": work["query_count"],
            "conversation_input_query_count": len(work["conversation_input_queries"]),
            "elapsed_ms": work["elapsed_ms"],
        }, sort_keys=True))
        monkeypatch.setattr(repository.state_store.database, "read", original_read)
