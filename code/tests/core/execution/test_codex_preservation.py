"""Recover persisted account-switch receipts against the effective database trace.

:module: execution.service
:importance: P1
"""
import pytest

from management_portal.execution.context import preservation as owner
from management_portal.execution.agent_data.data_store import AgentDataStore, stable_segment_id
from tests.support.preservation_port_test_support import source


def test_retired_receipt_cannot_authorize_a_commit():
    store = AgentDataStore()
    agent, binding = source(store)
    key = stable_segment_id("session-preservation", agent, "switch")
    receipt = {
        "schema": owner.SCHEMA, "operation_id": "switch", "agent_id": agent, "actor": "alice",
        "receipt_id": key, "source_binding": owner._identity(binding),
        "source": owner._source(store, agent, binding), "native_boundary": True,
        "seed": {"source_agent_id": agent, "schema": "tfi.provider-context-seed",
                 "segments": [], "empty_context": True},
    }
    metadata = {"kind": "session_preservation", "source": "execution", "prepared_sha256": owner._digest(receipt)}
    store.put_operation_record(segment_id=key, segment_type="harness", created_by_agent_id=agent,
                               content={"prepared": receipt}, metadata=metadata)
    with pytest.raises(ValueError, match="Agent trace receipt"):
        owner.commit_context_preservation(receipt, store=store)
