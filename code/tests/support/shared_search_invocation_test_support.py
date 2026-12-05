"""Shared test fixtures for shared search invocation."""

from __future__ import annotations
from management_portal.society_service.resident import execution_domain as resident_execution_domain, record_domain as resident_record_domain
import copy
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.society_service.resident import handoff as resident_handoff; from management_portal.society_service.runtime import shared_search_invocation as adapter
from management_portal.society_service import service_invocation_domain as domain
from management_portal.society_service.server import LocalSocietyService
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.society_service_test_support import publish_registered_lineage_members


LINEAGE = "lineage_0123456789ab"


RESIDENT = "resident_0123456789ab"


def activate_search(job):
    from management_portal.resources.semantic_search_store import KNOWLEDGE_SEARCHES
    with KNOWLEDGE_SEARCHES.locked():
        KNOWLEDGE_SEARCHES.save({**job, "status":"running"})
    return job


def job(actor="alice", generation=1, surface="knowledge", search_id=None):
    search_id = search_id or ("search-one" if actor == "alice" else "search-" + actor)
    return {"created_by": actor, "surface": surface, "search_id": search_id, "run_generation": generation}


class Executions:
    def __init__(self):
        self.requests = {}
        self.cancelled = []
        self.submitted = []
        self.lock = threading.Lock()
        self.lose_ack = False
        self.wait_hook = None

    def submit(self, request):
        with self.lock:
            if request.metadata["user_message_id"] in self.requests:
                return {}
            self.requests[request.metadata["user_message_id"]] = request
            self.submitted.append(request)
        if self.lose_ack:
            self.lose_ack = False
            raise ConnectionError("accepted but acknowledgement lost")
        return {"message_id": request.execution_id}

    def status(self, execution_id, *, actor, include_events=False, include_result=True):
        request = self.requests[execution_id]
        if request.actor != actor:
            raise KeyError(execution_id)
        state = "cancelled" if execution_id in self.cancelled else "completed"
        return {"status": state, "result": {"message_id": execution_id, "status": state,
                "output": {"message": request.prompt}, "usage": {}}}

    def cancel(self, execution_id, *, actor, reason=""):
        self.status(execution_id, actor=actor)
        self.cancelled.append(execution_id)
        return {"status": "cancelled"}

    def wait(self, execution_id, *, actor, timeout_seconds, cancellation_requested=None):
        if self.wait_hook:
            self.wait_hook()
        if cancellation_requested and cancellation_requested():
            self.cancel(execution_id, actor=actor)
        return self.status(execution_id, actor=actor)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    activate_search(job())
    activate_search(job("bob"))
    facade = LocalSocietyService()
    # The holder of the Portal duty search.knowledge, as semantic_search_surfaces reports it.
    binding = {"surface": "knowledge", "resident_id": RESIDENT,
               "lineage_id": LINEAGE, "invoke_policy": "active_portal_users"}
    registry = Mock()
    registry.resolve.side_effect = lambda surface: copy.deepcopy(binding)
    access = Mock()
    access.is_active.side_effect = lambda actor: actor in {"alice", "bob"}
    lineage = {"lineage_id": LINEAGE, "revision": 7, "nodes": [{"id": RESIDENT}],
               "created_at": "2026-09-25T00:00:00Z", "updated_at": "2026-09-25T00:00:00Z"}
    descriptor = {"resource_id": LINEAGE, "attributes": {"status": "active"}}
    resources = Mock()
    resources.get.side_effect = lambda selected, *, actor: copy.deepcopy(descriptor)
    catalogue = Mock()
    executions = Executions()
    monkeypatch.setattr(domain, "search_binding", lambda surface: registry.resolve(surface))
    monkeypatch.setattr(domain, "get_portal_access_store", lambda: access)
    monkeypatch.setattr(domain, "resource_port", resources)
    monkeypatch.setattr(lineage_aggregate, "read_lineage_state", lambda selected: copy.deepcopy(lineage))
    monkeypatch.setattr(domain.resident_catalog, "get_catalog", lambda: catalogue)
    monkeypatch.setattr(adapter, "get_society_service", lambda: facade)
    from management_portal.society_service.resident import input_scope as resident_input_scope, protocol as resident_protocol, domain as resident_domain, workspace_domain as resident_workspace_domain; from management_portal.society_service import invariant_locks
    from management_portal.society_service.state_store import LineageDataStore
    from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from management_portal.execution.service import ExecutionWaitTimeout
    state_store = LineageDataStore()
    state_store.put_lineage_definition(LINEAGE, {"lineage_id": LINEAGE, "nodes": [], "edges": []}, {})
    catalogue.state_store = state_store
    publish_registered_lineage_members(lineage, "alice")
    configured = state_store.resident_record(RESIDENT)
    configured.update(backend="provider_api", backend_route_id="approved")
    from management_portal.society_service.resident.settings_contract import stage_runtime_settings
    stage_runtime_settings(configured, {"model": "approved-model",
                                       "prompt_context": {"system_prompt": "Rank supplied candidates"}})
    state_store.put_resident_record(RESIDENT, configured, commit_configuration=True)
    resident = state_store.resident_record(RESIDENT)
    catalogue.get.side_effect = lambda selected, **kwargs: copy.deepcopy(resident)
    repository = ResidentConversationRepository(state_store, AgentDataStore())
    monkeypatch.setattr(resident_input_scope, "get_lineage_data_store", lambda: state_store)
    monkeypatch.setattr(resident_input_scope, "get_portal_access_store", lambda: access)
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path)
    monkeypatch.setattr(resident_protocol.resident_conversation_stream, "get_repository", lambda: repository)
    monkeypatch.setattr(resident_record_domain, "resolve_resident_runtime_target",
                        lambda rid, actor="", **kwargs: resident_domain.ResidentRuntimeTarget(rid, resident))
    monkeypatch.setattr(resident_protocol, "_resident_view", lambda target: {"resident_id": RESIDENT, "lineage_id": LINEAGE})
    monkeypatch.setattr(resident_protocol, "_conversation_controls", lambda *args: {})
    monkeypatch.setattr(resident_handoff, "get_society_service", lambda: facade)
    monkeypatch.setattr(resident_handoff, "ensure_notification_listener", lambda: None)
    monkeypatch.setattr(resident_handoff, "get_notification_hub", lambda: SimpleNamespace(sequence=0))
    original_state = resident_protocol.get_resident_input_state
    def state(rid, actor, mid):
        try:
            saved = original_state(rid, actor, mid)
            if saved['state'] in {'completed', 'failed', 'cancelled'}:
                return saved
        except KeyError:
            pass
        observed = executions.status(mid, actor=actor)
        status = observed.get("status")
        replies = []
        if status == "completed":
            text = (observed.get("result", {}).get("output") or {}).get("message", "")
            if text:
                reply_id = 'msg_' + __import__('hashlib').sha256(mid.encode()).hexdigest()[:32]
                repository.append_message(rid, {"message_id": reply_id, "role": "agent", "reply_to_message_id": mid,
                    "created_at": "2026-09-25T00:00:01Z", "content_parts": [{"type": "text", "text": text}]})
                replies = [reply_id]
        repository.set_input_state(rid, mid, status)
        return original_state(rid, actor, mid)
    monkeypatch.setattr(resident_protocol, "get_resident_input_state", state)
    def deliver(*, actor, identity, message, **kwargs):
        repository.commit_user_message(RESIDENT, {**message, "author_id": actor, "created_at": "2026-09-25T00:00:00Z"})
        mid = message["message_id"]
        request = resident_execution_domain._build_resident_execution_request(resident, {
            "actor": actor, "job_id": "job-" + mid, "user_message_id": mid,
            "raw_message": message["content_parts"][0]["text"],
        })
        executions.submit(request)
        repository.set_input_state(RESIDENT, mid, "queued")
        return {"input_state": {"state": "queued"}}
    monkeypatch.setattr(domain, "deliver_resident_message", deliver)
    def cancel(rid, actor, mid):
        result = executions.cancel(mid, actor=actor)
        repository.set_input_state(rid, mid, "cancelled")
        return result
    monkeypatch.setattr(domain, "cancel_resident_invocation", cancel)
    def wait(**kwargs):
        try:
            saved = original_state(kwargs['resident_id'], kwargs['actor'], kwargs['message_id'])
        except KeyError:
            saved = {}
        if saved.get('state') == 'completed':
            return resident_handoff._result_from_input_state(saved, kwargs, actor=kwargs['actor'])
        try:
            executions.wait(kwargs["message_id"], actor=kwargs["actor"], timeout_seconds=kwargs["timeout_seconds"],
                            cancellation_requested=kwargs.get("cancellation_requested"))
        except ExecutionWaitTimeout as exc:
            raise TimeoutError(str(exc)) from exc
        terminal = state(kwargs["resident_id"], kwargs["actor"], kwargs["message_id"])
        if terminal["state"] in {"failed", "cancelled"}:
            raise RuntimeError(terminal["state"])
        if terminal["state"] != "completed":
            raise TimeoutError("still running")
        return resident_handoff._result_from_input_state(terminal, kwargs, actor=kwargs["actor"])
    monkeypatch.setattr(adapter, "resume_and_wait", wait)
    monkeypatch.setattr(resident_handoff, "resume_and_wait", wait)
    return SimpleNamespace(owner=facade.service_invocation, binding=binding, registry=registry,
                           access=access, lineage=lineage, resident=resident, descriptor=descriptor,
                           resources=resources, catalogue=catalogue, executions=executions,
                           root=tmp_path)
