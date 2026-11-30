"""Shared test fixtures for effect script."""

from __future__ import annotations


class _Outcome:
    def __init__(self, status, result=None, error=None, instruction_id=""):
        self.status, self.result, self.error, self.instruction_id, self.replayed = status, result, error, instruction_id, False


class _Host:
    def __init__(self):
        self.registered = []

    def register_program_agent_invocation(self, lineage_id, target_id, message_id, event, wire_id, actor):
        self.registered.append((target_id, message_id))
        return {"message_id": message_id}

    def dispatch_lineage_program_event(self, *args, **kwargs):
        return {}


def _lineage(lineage_id: str) -> dict:
    from management_portal.society_service import state_store

    state_store.get_lineage_data_store().put_lineage_definition(
        lineage_id,
        {"schema": "tfi.lineage.v1", "schema_version": 1, "lineage_id": lineage_id,
         "title": "Effect script test", "nodes": [], "edges": [], "program": {
             "components": [{"id": "effect_aaaaaaaaaaaa", "kind": "effect", "config": {"script": "Ping"}}]}},
        {"schema": "tfi.lineage-runtime.v1", "lineage_id": lineage_id},
    )
    return {"lineage_id": lineage_id}


def _plan(script):
    return {"effects": {"effect_aaaaaaaaaaaa": {
        "effect_id": "effect_aaaaaaaaaaaa", "script": script,
        "endpoint_names": ["target"], "endpoints": {"target": "resident_bbbbbbbbbbbb"},
    }}, "event_sources": {}}
