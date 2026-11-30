"""JSON columns keep working on both column types while they move to JSONB.

New schemas create JSONB columns.  Live schemas keep JSON text until their
online conversion, so each store is also exercised after its columns are
turned back into text.  The 0/1 integer flags that become BOOLEAN in the same
conversion are exercised the same way.

:module: platform.core
"""

from tests.support.isa_test_support import installed_instruction_store
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import uuid

import pytest

from management_common.json_columns import json_text, json_value
from management_common.portal.database import portal_database
from management_portal.execution.agent_data import data_store as agent_data_store; from management_portal.execution.harness import auto_policy as harness_auto_policy, effectiveness as harness_effectiveness, evolution as harness_evolution, evolution_evaluation as harness_evolution_evaluation; from management_portal.execution.scheduler import service as scheduler_module
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.agent_data.operations import put_operation
from management_portal.execution.contracts import (
    ExecutionInputControl, ExecutionRequest, ExecutionResult, SessionOptions,
)
from management_portal.execution.conversation_projection import CHAT_SEGMENT
from management_portal.execution.harness.evolution_offline import TurnCalls, turn_calls_from_rows
from management_portal.execution.scheduler.rows import row_payload
from management_portal.hatg.contracts import InstructionCall
from management_portal.hatg import store as instruction_store
from management_portal.society_service import program_work_storage, relation_work_storage; from management_portal.society_service.resident import input_scope as resident_input_scope; from management_portal.society_service.graph import path_storage as trigger_path_storage
from management_portal.society_service.resident_context.store import ResidentContextStore
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.service_invocation_store import ServiceInvocationStore
from management_portal.society_service.state_store import LineageDataStore, create_lineage_data_schema
from management_portal.workbench.integration.resource_index_backend import IndexStore
from management_portal.resources.registry_store import RegistryStore
from management_portal.runtime.service_invocation_contract import ServiceInvocationConflict
from tests.support.database_test_support import register_owned_workspace
from tests.support.agent_data_store_test_support import _chat
from tests.support.harness_effectiveness_test_support import _decision
from tests.support.shared_search_invocation_test_support import job

COLUMN_TYPES = pytest.mark.parametrize("legacy", [False, True], ids=["jsonb", "json-text"])
RESIDENT = "resident_aaaaaaaaaaaa"
LINEAGE = "lineage_aaaaaaaaaaaa"


def column_types(connection, table, columns):
    rows = connection.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name=%s", (table,),
    ).fetchall()
    return {row["column_name"]: row["data_type"] for row in rows if row["column_name"] in columns}


def as_json_text(connection, table, columns):
    """Give the table the JSON text columns live schemas still have.

    Live schemas built the Trigger Path read indexes on their text columns. A
    JSONB index drops the no-op ``::jsonb`` cast, so these are rebuilt from their
    definitions after the change instead of being converted with the column.
    """
    indexes = {name: definition for name, definition in trigger_path_storage.READ_INDEXES.items()
               if definition.startswith((f"ON {table}(", f"ON {table} "))}
    for name in indexes:
        connection.execute(f"DROP INDEX IF EXISTS {name}")
    for column in columns:
        connection.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE TEXT USING {column}::text")
    for name, definition in indexes.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def schema(prefix):
    return portal_database(schema=f"{prefix}_{uuid.uuid4().hex[:8]}")


def lineage_schema():
    # Workspace deletion binds to the registered Lineage schema in the same
    # transaction. The test fixture already gives every case a private schema
    # namespace; use the domain owner so these cross-schema bindings stay real.
    return LineageDataStore().database


@pytest.fixture
def guarded_lineage_database():
    """Use the installed directory guards, regardless of prior shard cases."""
    from psycopg.errors import RaiseException
    from management_common.directory import dependencies as deps
    from management_portal.resource_composition import initialize_installed_dependencies

    database = lineage_schema()
    database.write(initialize_installed_dependencies)

    def assert_legacy_writes_refused():
        for table, key, value in (("lineages", "lineage_id", "lineage_000000000099"),
                                  ("residents", "resident_id", "resident_000000000099")):
            columns = key + (",deleted_at" if table == "residents" else "")
            values = "%s,now()" if table == "residents" else "%s"
            with pytest.raises(RaiseException, match="Directory dependency writer upgrade required"):
                database.write(lambda c: c.execute(
                    f"INSERT INTO {table}({columns}) VALUES ({values})", (value,)))
            with database.read() as connection:
                assert not connection.execute(f"SELECT 1 FROM {table} WHERE {key}=%s", (value,)).fetchone()
                deps.require_ready(connection)

    assert_legacy_writes_refused()
    yield database
    # The fixtures neither disable the trigger nor leak a transaction-local
    # writer capability into the next caller.
    assert_legacy_writes_refused()


def _prepare_lineage_identity(connection):
    from management_common.directory.cleanup_store import DirectoryCleanupStore
    from management_common.directory import dependencies as deps
    from management_portal.society_service.directory_owner import record_lineage_directory

    DirectoryCleanupStore().lock(connection)
    deps.prepare_write(connection)
    connection.execute("INSERT INTO lineages(lineage_id) VALUES (%s)", (LINEAGE,))
    record_lineage_directory(connection, LINEAGE, "")


def _prepare_retired_identity(connection):
    from management_common.directory.cleanup_store import DirectoryCleanupStore
    from management_common.directory import dependencies as deps

    DirectoryCleanupStore().lock(connection)
    deps.prepare_write(connection)
    connection.execute("INSERT INTO residents(resident_id, deleted_at) VALUES (%s, now())", (RESIDENT,))
    # Retained grant history belongs to a tombstone, not a live directory.
    deps.replace(connection, "identity", RESIDENT, [])


@pytest.mark.parametrize("kind", ["lineage", "retired-resident"])
def test_historical_identity_fixture_rolls_back_with_directory_projection(guarded_lineage_database, kind):
    from management_common.directory import dependencies as deps
    database = guarded_lineage_database
    table, key, identity, prepare = (
        ("lineages", "lineage_id", LINEAGE, _prepare_lineage_identity) if kind == "lineage"
        else ("residents", "resident_id", RESIDENT, _prepare_retired_identity)
    )
    class RollbackProbe(Exception):
        pass
    with pytest.raises(RollbackProbe), database.transaction() as connection:
        prepare(connection)
        assert connection.execute(f"SELECT 1 FROM {table} WHERE {key}=%s", (identity,)).fetchone()
        entries = connection.execute(f"SELECT * FROM {deps.schema()}.directory_dependencies WHERE kind='identity' AND object_id=%s", (identity,)).fetchall()
        assert bool(entries) == (kind == "lineage")
        raise RollbackProbe()
    with database.read() as connection:
        assert not connection.execute(f"SELECT 1 FROM {table} WHERE {key}=%s", (identity,)).fetchone()
        assert not connection.execute(f"SELECT 1 FROM {deps.schema()}.directory_dependencies WHERE kind='identity' AND object_id=%s", (identity,)).fetchone()
        deps.require_ready(connection)


def test_json_text_stores_a_nul_character_as_the_replacement_character():
    """JSON 文本将空字符替换为替代字符"""
    assert json_text({"a\x00": ["b\x00", ("c",)]}, ensure_ascii=False) == '{"a�": ["b�", ["c"]]}'
    assert json_text({"path": "C:\\u0000"}) == '{"path": "C:\\\\u0000"}'
    assert json_value('{"a": 1}') == {"a": 1}
    assert json_value({"a": 1}) == {"a": 1}
    assert json_value(None) is None


@pytest.mark.parametrize("column_type", ["jsonb"])
def test_instruction_records_read_and_write_both_column_types(column_type):
    """指令记录保留 JSONB 写入、回读与待恢复查询。"""
    columns = ("references_json", "error_json")
    database = schema("json_hatg")
    store = installed_instruction_store(database)
    for instruction_id, code in (("inst_a", "instruction.projection_pending"), ("inst_b", "instruction.failed")):
        store.begin(
            instruction_id=instruction_id,
            call=InstructionCall.from_payload({"instruction": "GetResident", "idempotency_key": instruction_id}),
            caller="resident_aaaaaaaaaaaa", entry="test", scope=("resident", "resident_aaaaaaaaaaaa"),
            now="2026-10-16T00:00:00Z",
        )
        assert store.get(instruction_id)["references"] is None
        store.finish(
            instruction_id, status="failed", now="2026-10-16T00:00:01Z", result={"status": "ok"},
            error={"code": code, "message": "bad\x00byte"},
        )

    record = store.get("inst_b")
    assert record["references"] == {"status": "ok"}
    assert record["error"]["message"] == "bad�byte"
    assert [item["instruction_id"] for item in store.pending_projections()] == ["inst_a"]
    with database.read() as connection:
        assert set(column_types(connection, "instruction_executions", columns).values()) == {column_type}


RESIDENT_CONTEXT_COLUMNS = {
    "work_summaries": ("source_versions",),
    "work_summary_layers": ("layers", "maintenance"),
    "snapshots": ("message_ids_json",),
    "summary_jobs": ("evidence_json",),
    "routing_eval_cases": ("ground_truth_json", "tags_json"),
    "routing_eval_submissions": ("predicted_json",),
    "service_state": ("value_json",),
}


def test_resident_context_documents_read_and_write_native_json():
    store = ResidentContextStore(database=schema("json_context"))
    store.install()
    store.upsert_catalog([{"resident_id": RESIDENT, "lineage_id": "lineage_aaaaaaaaaaaa", "title": "A"}])

    assert store.write_work_summary(RESIDENT, RESIDENT, {"current_focus": "a\x00b"}, [], {"m": "1"})["revision"] == 1
    # The same summary, or none, leaves the revision where it is.
    assert store.write_work_summary(RESIDENT, RESIDENT, {"current_focus": "a\x00b"}, [], {"m": "2"})["revision"] == 1
    summary = store.write_work_summary(RESIDENT, RESIDENT, None, [], {"m": "3"})
    expected_summary = {"current_focus": "a�b", "active_threads": [], "durable_expertise": [],
                        "recent_results": [], "primary_ownership": [], "supporting_expertise": [],
                        "branch_delta": "", "route_when": [], "avoid_when": []}
    assert (summary["revision"], summary["summary"], summary["source_versions"]) == (1, expected_summary, {"m": "3"})
    with store.read() as connection:
        layers = connection.execute("SELECT layers FROM work_summary_layers WHERE resident_id=%s", (RESIDENT,)).fetchone()[0]
        assert layers["recent"]["current_focus"] == "a�b"
        assert "summary_json" not in column_types(connection, "work_summaries", ("summary_json",))

    store.enqueue(RESIDENT, mode="full", reason="test")
    [job] = store.take_jobs_to_prepare(5, lease_seconds=60)
    assert job["evidence_json"] == {}
    assert store.mark_ready(RESIDENT, {"source": {"message_ids": ["m1"], "cursor": 3}})
    [claim] = store.claim_ready_jobs("writer", limit=None, lease_seconds=60, evidence_budget=1)
    assert claim["evidence_chars"] > 0
    assert store.claimed_job(claim["claim_id"], "writer")["evidence"]["source"]["cursor"] == 3
    store.complete_claimed(
        claim["claim_id"], "writer", summary={"current_focus": "c"}, summary_text="c",
        model_version="m", account_id="a", prompt_version="p",
    )
    resident = store.resident(RESIDENT)
    assert (resident["summary"], resident["summary_revision"], resident["message_ids"]) == ({**expected_summary, "current_focus": "c"}, 2, ["m1"])

    store.enqueue(RESIDENT, mode="full", reason="again")
    store.take_jobs_to_prepare(5, lease_seconds=60)
    store.mark_ready(RESIDENT, {"source": {"cursor": 4}})
    store.fail_job(RESIDENT, "failed", retry_at="2026-10-16T00:00:00Z")
    assert store.summary_job(RESIDENT)["evidence_json"] == {}

    case = {"case_id": "case_a", "query": "q", "ground_truth": {"resident_id": RESIDENT}, "tags": ["t"]}
    assert store.add_routing_eval_case(case)["added"] is True
    assert store.add_routing_eval_case({**case, "case_id": "case_b"}) == {"case_id": "case_a", "added": False}
    store.record_routing_eval_submission({
        "submission_id": "sub_a", "query": "q", "predicted": [RESIDENT], "ground_truth_resident_id": RESIDENT,
        "ground_truth_action": "deliver", "submitted_by": "tester",
    })
    assert store.hold_worker_lease("one", ttl_seconds=60) is True
    assert store.hold_worker_lease("two", ttl_seconds=60) is False
    assert store.worker_lease()["holder"] == "one"
    store.release_worker_lease("one")
    assert store.worker_lease() == {}

    with store.read() as connection:
        types = {
            column_type
            for table, columns in RESIDENT_CONTEXT_COLUMNS.items()
            for column_type in column_types(connection, table, columns).values()
        }
    assert types == {"jsonb"}


@COLUMN_TYPES
def test_registry_documents_read_and_write_both_column_types(legacy):
    """注册文档兼容 text 与 jsonb 列的读写"""
    store = RegistryStore()
    from management_portal.resources.registry_store import initialize_directory_owner
    collection = "resident" if legacy else "test_untyped"
    if legacy:
        store.database = schema("json_registry")
        store.revision(collection)
    else:
        with store.database.transaction() as connection:
            initialize_directory_owner(connection)
    if legacy:
        store.database.write(lambda connection: as_json_text(connection, "registry_documents", ("document_json",)))
    with store.writer(collection) as writer:
        writer.put(collection, RESIDENT, {"title": "a\x00b", "tags": ["x"]})
        assert writer.get(collection, RESIDENT) == {"title": "a�b", "tags": ["x"]}
    assert store.get(collection, RESIDENT) == {"title": "a�b", "tags": ["x"]}
    assert store.get_many(collection, [RESIDENT]) == {RESIDENT: {"title": "a�b", "tags": ["x"]}}
    assert store.changes_since(collection, 0)[1] == {RESIDENT: {"title": "a�b", "tags": ["x"]}}
    with store.database.read() as connection:
        assert column_types(connection, "registry_documents", ("document_json",)) == {
            "document_json": "text" if legacy else "jsonb"
        }


@COLUMN_TYPES
def test_resource_index_records_reload_from_both_column_types(legacy, monkeypatch):
    """资源索引记录可从 text 与 jsonb 列重新加载"""
    configure_runtime(resource_schema=f'json_index_{uuid.uuid4().hex[:8]}')
    from management_portal.society_service.shared.resource_index_store import install_index_schema
    install_index_schema()
    store = IndexStore()
    if legacy:
        store.database.write(lambda connection: (
            as_json_text(connection, "resource_index_records", ("record_json",)),
            as_json_text(connection, "resource_index_adapters", ("status_json",)),
        ))
    record = {
        "resource_id": "review_abcdef012345", "resource_type": "review", "title": "a\x00b",
        "source": {"adapter": "paper_review", "path": "/tmp/review.md"}, "attributes": {},
    }
    store.publish_snapshot("paper_review", [record], {"review_count": 1})
    reloaded = IndexStore()
    assert reloaded.internal_get("review_abcdef012345")["title"] == "a�b"
    assert reloaded.status()["adapters"]["paper_review"]["source_state"]["review_count"] == 1


PROGRAM_COLUMNS = {
    "event_source_progress": ("checkpoint_json",), "pending_event_deliveries": ("delivery_json",),
    "workspace_handoff_work": ("progress_json",), "operator_work": ("checkpoint_json",),
    "pending_expiry_notices": ("notice_json",), "resident_delivery_profiles": ("checkpoint_json",),
    "context_absorption_work": ("progress_json",),
}


def test_program_and_relation_work_read_native_json(guarded_lineage_database):
    database = guarded_lineage_database
    database.write(_prepare_lineage_identity)
    with program_work_storage.transaction(database, LINEAGE) as work:
        work["event_sources"]["source_a"] = {"cursor": "a\x00b"}
        work["event_wires"]["wire_a"] = {"pending_events": [{"claim_token": "c1", "event": {"id": "e1"}}]}
        work["operators"]["operator_a"] = {"pending_deliveries": {}}
        work["delivery_profiles"]["message_a"] = {"wire_id": "wire_a"}
        work["expired_deliveries"] = [{"wire_id": "wire_a", "cursor": "2"}]
    relations = {"edge_a": {"handoff": {"status": "sent"}, "absorption": {"target_message_id": "m"}}}
    database.write(lambda connection: relation_work_storage.put(connection, LINEAGE, {}, relations))

    with program_work_storage.transaction(database, LINEAGE) as work:
        assert work["event_sources"]["source_a"] == {"cursor": "a�b"}
        assert work["operators"]["operator_a"] == {"pending_deliveries": {}}
    assert work.changed is False
    with database.read() as connection:
        assert program_work_storage.read(connection, LINEAGE) == {
            "event_sources": {"source_a": {"cursor": "a�b"}},
            "event_wires": {"wire_a": {"pending_events": [{"claim_token": "c1", "event": {"id": "e1"}}]}},
            "operators": {"operator_a": {"pending_deliveries": {}}},
            "delivery_profiles": {"message_a": {"wire_id": "wire_a"}},
            "expired_deliveries": [{"wire_id": "wire_a", "cursor": "2"}],
        }
        assert relation_work_storage.read(connection, LINEAGE) == relations
        types = {
            table: column_types(connection, table, columns)
            for table, columns in PROGRAM_COLUMNS.items()
        }
    assert types == {table: dict.fromkeys(columns, "jsonb") for table, columns in PROGRAM_COLUMNS.items()}


def test_trigger_path_accepts_retried_native_occurrence():
    database = lineage_schema()
    occurrence = {
        "lineage_id": LINEAGE, "root_kind": "event", "occurrence_id": "event_a", "root_node_id": "source_a",
        "cause_kind": "input", "cause_id": "message_a", "occurred_at": "2026-10-16T00:00:00Z",
        "input": {"id": "event_a", "payload": {"b": 1, "a": "x\x00"}},
    }

    def begin(connection, **changes):
        return trigger_path_storage.begin(connection, **{**occurrence, **changes})

    identity = database.write(begin)
    assert database.write(begin) == identity
    with pytest.raises(ValueError, match="input_json"):
        database.write(lambda connection: begin(connection, input={"id": "event_a", "payload": {"b": 2}}))

    def advance(connection):
        step = trigger_path_storage.admit_step(
            connection, trigger_path_id=identity, node_id="source_a", kind="event", activation_key="event_a",
            created_at="2026-10-16T00:00:00Z", checkpoint={"attempt": 1},
        )
        trigger_path_storage.transition_step(connection, step, status="running", at="2026-10-16T00:00:01Z",
                                             checkpoint={"attempt": 2}, result={"outputs": {"n": 1}})

    database.write(advance)
    with database.read() as connection:
        path = trigger_path_storage.read(connection, identity)
        assert path["input"] == {"id": "event_a", "payload": {"b": 1, "a": "x�"}}
        assert [(step["checkpoint"], step["result"]) for step in path["steps"]] == [({"attempt": 2}, {"outputs": {"n": 1}})]
        assert column_types(connection, "trigger_paths", ("input_json",)) == {"input_json": "jsonb"}


def test_input_scope_accepts_same_native_grant(monkeypatch, guarded_lineage_database):
    database = guarded_lineage_database
    database.write(_prepare_retired_identity)
    monkeypatch.setattr(resident_input_scope, "_database", lambda: database)
    grant = {"resident_id": RESIDENT, "message_id": "message_a", "actor": "user_a"}
    resident_input_scope.register(**grant, profile={"b": [1], "a": "x"})
    resident_input_scope.register(**grant, profile={"a": "x", "b": [1]})
    with pytest.raises(ValueError, match="immutable"):
        resident_input_scope.register(**grant, profile={"a": "y", "b": [1]})
    assert resident_input_scope.get(RESIDENT, "message_a") == {"actor": "user_a", "profile": {"a": "x", "b": [1]}}
    with database.read() as connection:
        assert column_types(connection, "input_scopes", ("descriptor",)) == {"descriptor": "jsonb"}


def test_conversation_state_written_again_unchanged_records_no_event():
    """对话状态以相同内容再次写入时不记录事件"""
    store = LineageDataStore()
    store.database.write(lambda connection: connection.execute(
        "INSERT INTO residents(resident_id,title,backend,created_by,owned_workspace_id) VALUES (%s,'','codex','',%s)",
        (RESIDENT, register_owned_workspace(connection, RESIDENT)),
    ))
    agent_data = AgentDataStore()
    agent_data.ensure_agent(RESIDENT, actor_ref="sample_admin")
    repository = ResidentConversationRepository(store, agent_data)

    assert repository.set_state(RESIDENT, {"work_state": "running", "active_message_id": "m"}) is not None
    assert repository.set_state(RESIDENT, {"active_message_id": "m", "work_state": "running"}) is None
    with store.database.read() as connection:
        assert column_types(connection, "conversation_states", ("state_json", "activity_json")) == {
            "state_json": "jsonb", "activity_json": "jsonb",
        }


AGENT_COLUMNS = {
    "segments": ("metadata_json",),
    "segment_relations": ("metadata_json",),
    "agent_operations": ("data_json",),
    "provider_bindings": ("harness_tool_names_json",),
    "executions": ("usage_json",),
}
SENDER, NOTIFIER = "resident_bbbbbbbbbbbb", "resident_cccccccccccc"


def agent_store(monkeypatch):
    database = schema("json_agent")
    monkeypatch.setattr(agent_data_store, "portal_database", lambda schema: database)
    from management_portal.execution.agent_data.data_tables import initialize_agent_data
    with database.install_schema() as connection:
        initialize_agent_data(connection)
    return AgentDataStore()


def plan(connection, query, parameters=()):
    connection.execute("SET LOCAL enable_seqscan=off")
    return "\n".join(str(row[0]) for row in connection.execute("EXPLAIN (COSTS OFF) " + query, parameters))


def test_agent_records_read_and_write_jsonb(monkeypatch):
    """Agent 的 Segment、操作、会话绑定与执行用量使用 jsonb 列读写"""
    store = agent_store(monkeypatch)
    to_et = [{"kind": "user", "id": "CASE-A"}]
    store.display_chat_message(SENDER, {**_chat("msg_0000000000000b01", "agent", "周报已写好",
                                                created_at="2026-10-06T01:00:00Z"), "recipients": to_et})
    # A message without text stays an operational notice.
    store.display_chat_message(NOTIFIER, {**_chat("msg_0000000000000b02", "agent", "",
                                                  created_at="2026-10-06T02:00:00Z"), "recipients": to_et})
    for _ in range(2):
        store.put_segment(segment_id="segment_note", segment_type="harness", content="note",
                          metadata={"note": "a\x00b", "b": [1]}, created_by_agent_id=SENDER)
        store.add_relations([{"relation_type": "derived_from", "source_segment_id": "segment_note",
                              "target_segment_id": "segment_note", "operation_id": "op", "metadata": {"a": "\x00"}}])
        store.database.write(lambda connection: put_operation(
            connection, operation_id="operation_a", kind="receipt", agent_id=SENDER,
            created_at="2026-10-06T03:00:00Z", data={"z": "\x00", "a": 1}))
    session = store.ensure_provider_session(provider="codex", backend_route_id="zero", backend_session_id="thread",
                                            agent_id=SENDER, actor_ref="sample_admin")
    store.bind_provider_session("binding_a", session["provider_session_ref"], harness_tool_names=["Write", "Read"])
    store.bind_provider_session("binding_a", session["provider_session_ref"], context_fingerprint="f")
    store.begin_execution(execution_id="execution_a", agent_id=SENDER, actor_ref="sample_admin", provider="codex",
                          started_at="2026-10-06T03:00:00Z")
    for _ in range(2):
        store.finish_execution("execution_a", status="completed", finished_at="2026-10-06T03:00:01Z",
                               usage={"input_tokens": 3})
        store.record_accounted_usage("execution_a", {"input_tokens": 5})

    assert store.segment("segment_note")["metadata"] == {"note": "a�b", "b": [1]}
    assert store.provider_binding("binding_a")["harness_tool_names"] == ("Read", "Write")
    assert store.execution("execution_a")["usage"] == {"input_tokens": 3, "accounted": {"input_tokens": 5}}
    assert store.chat_actor_activity("CASE-A") == {NOTIFIER: "2026-10-06T02:00:00Z", SENDER: "2026-10-06T01:00:00Z"}
    summaries = store.chat_conversation_summaries([SENDER, NOTIFIER], "CASE-A")
    assert summaries[SENDER]["actor_addressed_message_id"] == "msg_0000000000000b01"
    assert summaries[NOTIFIER]["actor_addressed_message_id"] == "msg_0000000000000b02"
    assert [message["message_id"] for message in store.read_chat_messages(NOTIFIER)] == ["msg_0000000000000b02"]
    with store.database.read() as connection:
        assert {table: column_types(connection, table, columns) for table, columns in AGENT_COLUMNS.items()} == {
            table: {column: "jsonb" for column in columns} for table, columns in AGENT_COLUMNS.items()
        }


def test_agent_chat_reads_use_jsonb_indexes(monkeypatch):
    """Chat 按消息 ID 读取时使用 JSONB 索引"""
    store = agent_store(monkeypatch)
    by_message = ("SELECT segment.segment_id FROM segments segment "
                  f"WHERE {CHAT_SEGMENT} AND segment.metadata_json #>> '{{message,message_id}}' = %s")
    # Chat finds a message, Segment or notice, in the projection.
    by_identity = ("SELECT position.source_id FROM chat_message_positions position "
                   "WHERE position.message_id = %s AND position.sequence_id = %s AND position.source_kind <> 'sync'")
    with store.database.read_transaction() as connection:
        message_plan = plan(connection, by_message, ("msg_0000000000000b01",))
        identity_plan = plan(connection, by_identity, ("msg_0000000000000b01", "sequence"))
    assert "segments_message_idx" in message_plan
    assert "chat_message_positions_identity_idx" in identity_plan


RUNTIME_COLUMNS = {
    "executions": ("request_json", "checkpoint_json", "result_json", "usage_accounted_json"),
    "execution_workers": ("capabilities_json",),
    "execution_token_usage_events": ("usage_json",),
    "execution_input_controls": ("input_json",),
}
RUNTIME_FLAGS = ("cancel_requested", "usage_accounted")
WORKER = "json-worker"


def as_integer_flags(connection, table, columns):
    """Give the table the BIGINT 0/1 flags live schemas still have."""
    for column in columns:
        connection.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP DEFAULT, "
                           f"ALTER COLUMN {column} TYPE BIGINT USING {column}::int, "
                           f"ALTER COLUMN {column} SET DEFAULT 0")


def runtime_scheduler(monkeypatch, legacy):
    database = schema("json_runtime")
    monkeypatch.setattr(scheduler_module, "portal_database", lambda schema: database)
    from management_portal.execution.scheduler.schema import initialize_execution_store
    with database.install_schema() as connection:
        initialize_execution_store(connection)
        if legacy:
            as_integer_flags(connection, "executions", RUNTIME_FLAGS)
    scheduler = scheduler_module.Scheduler(dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    scheduler.register_worker(worker_id=WORKER, build_id="test", capabilities=["agent_session:codex"])
    return scheduler


@pytest.mark.parametrize("legacy", [False, True], ids=["boolean", "integer"])
def test_execution_runtime_reads_and_writes_both_column_types(legacy, monkeypatch):
    """执行记录的请求、检查点、结果与用量使用 JSONB 并兼容整数标志"""
    scheduler = runtime_scheduler(monkeypatch, legacy)
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="a\x00b", service_type="agent_session", provider="codex", operation="turn",
        session=SessionOptions(mode="persistent", binding_id="binding_json", backend_route_id="one"),
    )
    for _ in range(2):
        # The retry matches the digest of the request as first submitted.
        scheduler.submit(request)
    queued = scheduler.states({request.execution_id: "sample_admin"})[request.execution_id]
    assert (queued["status"], queued["scheduler"]["cancel_requested"]) == ("queued", False)
    claim = scheduler.claim(worker_id=WORKER, capabilities=["agent_session:codex"])
    owner = {"worker_id": WORKER, "claim_token": claim["claim_token"]}
    scheduler.start(request.execution_id, **owner)
    scheduler.checkpoint(request.execution_id, checkpoint={"resumable": True, "turn_id": "turn-1"}, **owner)
    control = ExecutionInputControl.new(execution_id=request.execution_id, actor="sample_admin",
                                        input=[{"type": "text", "text": "more"}], expected_turn_id="turn-1")
    for _ in range(2):
        scheduler.submit_input_control(control)
    last = {"inputTokens": 7, "cachedInputTokens": 0, "outputTokens": 2, "totalTokens": 9}
    scheduler.record_token_usage_delta(request.execution_id, event_id="request-0", usage={"last": last}, **owner)
    scheduler.active_requests._scheduling_memo.clear()
    with scheduler.changes.connect() as connection:
        [(_, scheduling)] = scheduler.active_requests.scheduling_requests(connection)
    assert scheduling["session"]["binding_id"] == "binding_json"
    scheduler.finish(ExecutionResult(execution_id=request.execution_id, status="completed",
                                     output={"message": "done"}, usage={"last": last}), **owner)

    def stored():
        with scheduler.database.read() as connection:
            return row_payload(connection.execute("SELECT * FROM executions").fetchone())

    finished = stored()
    assert finished["request"]["prompt"] == "a�b"
    assert finished["checkpoint"]["turn_id"] == "turn-1"
    assert finished["result"]["output"] == {"message": "done"}
    assert finished["result"]["accounted_usage"]["total_tokens"] == 9
    assert scheduler.input_control(control.control_id)["input"] == [{"type": "text", "text": "more"}]
    assert [worker["capabilities"] for worker in scheduler.health()["workers"]] == [["agent_session:codex"]]
    scheduler.acknowledge(request.execution_id, actor="sample_admin")
    acknowledged = stored()
    assert (acknowledged["request"], acknowledged["checkpoint"]) == ({}, {})
    assert acknowledged["result"]["output"] == {"message": "done"}
    with scheduler.database.read() as connection:
        assert connection.execute("SELECT usage_accounted FROM executions WHERE execution_id = %s",
                                  (request.execution_id,)).fetchone()["usage_accounted"] == 1

    # A queued execution is cancelled at once; a claimed one is asked to stop and
    # leaves the executions that count against capacity.
    queued, running = (ExecutionRequest.new(
        actor="sample_admin", prompt=name, service_type="agent_session", provider="codex", operation="turn",
        session=SessionOptions(mode="persistent", binding_id=name, backend_route_id="one"),
    ) for name in ("binding_queued", "binding_running"))
    scheduler.submit(queued)
    assert scheduler.cancel(queued.execution_id, actor="sample_admin")["status"] == "cancelled"
    scheduler.submit(running)
    assert scheduler.claim(worker_id=WORKER, capabilities=["agent_session:codex"])["claimed"]
    with scheduler.changes.connect() as connection:
        assert [item for item, _ in scheduler.active_requests.scheduling_requests(connection, uncancelled=True)] == [
            running.execution_id]
    scheduler.cancel(running.execution_id, actor="sample_admin")
    states = scheduler.states({queued.execution_id: "sample_admin", running.execution_id: "sample_admin"})
    assert [states[item.execution_id]["scheduler"]["cancel_requested"] for item in (queued, running)] == [True, True]
    with scheduler.changes.connect() as connection:
        assert scheduler.active_requests.scheduling_requests(connection, uncancelled=True) == []
    with scheduler.database.read() as connection:
        assert {table: column_types(connection, table, columns) for table, columns in RUNTIME_COLUMNS.items()} == {
            table: {column: "jsonb" for column in columns} for table, columns in RUNTIME_COLUMNS.items()
        }
        assert column_types(connection, "executions", RUNTIME_FLAGS) == {
            column: "bigint" if legacy else "boolean" for column in RUNTIME_FLAGS}


HARNESS_COLUMNS = {
    "harness_policy_cells": ("champion_json", "challenger_json", "evaluation_json"),
    "harness_policy_events": ("champion_json", "challenger_json", "evidence_json"),
    "harness_turn_calls": ("compaction_json", "calls_json", "compactions_json"),
}
OBSERVATION_COLUMNS = (
    "production_plan_json", "shadow_plan_json", "shadow_diff_json", "actual_actions_json",
    "action_outcomes_json", "signals_json",
)
OBSERVATION_FLAGS = ("provider_latency_observed", "queue_wait_observed")


def harness_stores(monkeypatch, legacy):
    evolution_database, policy_database, effectiveness_database = (
        schema("json_evolution"), schema("json_policy"), schema("json_effectiveness"))
    monkeypatch.setattr(harness_evolution, "portal_database", lambda schema: evolution_database)
    monkeypatch.setattr(harness_auto_policy, "portal_database", lambda schema: policy_database)
    for module in (harness_effectiveness, harness_evolution_evaluation):
        monkeypatch.setattr(module, "portal_database", lambda schema: effectiveness_database)
    evolution = harness_evolution.HarnessEvolutionStore()
    policy = harness_auto_policy.HarnessAutoPolicyStateStore()
    effectiveness = harness_effectiveness.HarnessEffectivenessStore()
    evolution.install()
    policy.install()
    with effectiveness_database.install_schema() as connection:
        effectiveness.install_tables(connection)
        if legacy:
            connection.execute("DROP VIEW harness_observations")
            as_integer_flags(connection, "harness_strategy_observations", OBSERVATION_FLAGS)
            harness_effectiveness.create_observation_view(connection)
    return evolution, policy, effectiveness


@pytest.mark.parametrize("legacy", [False, True], ids=["boolean", "integer"])
def test_harness_records_read_and_write_both_column_types(legacy, monkeypatch):
    """Harness 策略、轮次调用与效果观察记录使用 JSONB 并兼容整数标志"""
    evolution, policy, effectiveness = harness_stores(monkeypatch, legacy)
    started = evolution.start_challenger("claude", "repository_work", {"compaction_max_context_tokens": 300_000},
                                         actor="t")
    assert evolution.delete("claude", "repository_work", "rolled_back", actor="t",
                            evidence={"why": "a\x00"}).challenger is None
    evolution.freeze("claude", "repository_work", actor="t")
    assert evolution.cell("claude", "repository_work").challenger is None
    frozen, deleted, start = evolution.events(provider="claude")
    assert (frozen["challenger"], deleted["challenger"], start["challenger"]) == (
        None, started.challenger, started.challenger)
    assert deleted["evidence"] == {"why": "a�"}
    turn = TurnCalls(execution_id="execution_t", agent_id=SENDER, provider="claude", cell="claude/repository_work",
                     arm="champion", version=1, recorded_at=1.0, compaction={"limit": 5}, calls=((1.0, 10, 5),),
                     compactions=(2.0,))
    evolution.write_turn_calls([turn], keep_since=0)
    [stored] = evolution.turn_calls(since=0)
    assert (stored["compaction"], stored["calls"], stored["compactions"]) == ({"limit": 5}, [[1.0, 10, 5]], [2.0])

    assert policy.save("scope", {"profile": "a\x00"}) and policy.flush()
    assert harness_auto_policy.HarnessAutoPolicyStateStore().load("scope") == {"profile": "a�"}

    try:
        effectiveness.record_turn(decision=_decision("execution_o"),
                                  details={"status": "completed", "provider_wall_ms": 120}, result=None)
        effectiveness.flush()
    finally:
        effectiveness.close()
    [outcome] = harness_evolution_evaluation.load_outcomes(since=0)
    assert (outcome.execution_id, outcome.plan) == ("execution_o", ("inline_media_history",))
    with effectiveness.database.read() as connection:
        observation = dict(connection.execute(
            "SELECT execution_id, provider, load_family, signals_json, action_outcomes_json FROM harness_observations"
        ).fetchone())
        flags = connection.execute(f"SELECT {','.join(OBSERVATION_FLAGS)} FROM harness_observations").fetchone()
        assert set(column_types(connection, "harness_strategy_observations", OBSERVATION_COLUMNS).values()) == {
            "jsonb"
        }
        assert set(column_types(connection, "harness_strategy_observations", OBSERVATION_FLAGS).values()) == {
            "bigint" if legacy else "boolean"
        }
    assert [bool(flags[name]) for name in OBSERVATION_FLAGS] == [True, False]
    usage = {"input_tokens": 10, "cached_input_tokens": 4}
    called = turn_calls_from_rows(
        {**observation, "agent_id": SENDER, "recorded_at": 1.0, "checkpoint_json": {}},
        [{"occurred_at": "2026-10-16T00:00:00Z", "usage_json": usage}], [],
    )
    assert called.calls == ((1792108800.0, 10, 4),)
    with evolution.database.read() as connection:
        assert {table: column_types(connection, table, columns) for table, columns in HARNESS_COLUMNS.items()} == {
            table: {column: "jsonb" for column in columns} for table, columns in HARNESS_COLUMNS.items()
        }


@COLUMN_TYPES
def test_a_deleted_search_stays_deleted_on_both_column_types(legacy):
    """已删除的检索在整数与布尔标志列上都保持删除并拒绝再次预留"""
    database = schema("flag_search")
    store = ServiceInvocationStore(database)
    store.install()
    if legacy:
        database.write(lambda connection: as_integer_flags(connection, "service_search_heads", ("deleted",)))
    assert store.cancel(job(), "knowledge", deleted=True)["fence_reason"] == "deleted"
    with pytest.raises(ServiceInvocationConflict, match="stale or deleted"):
        store.reserve(job(generation=2), "knowledge", {"plan_fingerprint": "plan"})
    with database.read() as connection:
        assert column_types(connection, "service_search_heads", ("deleted",)) == {
            "deleted": "bigint" if legacy else "boolean"}
