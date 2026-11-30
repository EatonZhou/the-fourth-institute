"""Shared test fixtures for execution planned handover."""

from unittest import mock
import pytest
from management_common.json_columns import json_value
from management_portal.execution.providers.codex_app_server_protocol import CodexTurnInterrupted
from management_portal.execution import backend_contracts; from management_portal.execution.providers.codex import backend as codex_backend
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.session.manager import RuntimeSession


THREAD_ID = "019f0000-0000-7000-8000-000000000498"


TURN_ID = "turn-before-update"


@pytest.fixture
def handover_claim(tmp_path):
    scheduler = Scheduler(
        dispatch_interval_min_seconds=0,
        dispatch_interval_max_seconds=0,
    )
    scheduler.register_worker(
        worker_id="dev:old", build_id="old",
        capabilities=["agent_session:codex"], pid=1,
    )
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="finish the original task",
        service_type="agent_session", provider="codex", operation="turn",
        session=SessionOptions(mode="stateless", backend_route_id="zero"),
    )
    scheduler.submit(request)
    claim = scheduler.claim(worker_id="dev:old", capabilities=["agent_session:codex"])
    owner = {"worker_id": "dev:old", "claim_token": claim["claim_token"]}
    scheduler.start(request.execution_id, **owner)
    return scheduler, request, owner


def accepted_checkpoint():
    return {
        "provider": "codex", "operation": "turn", "resumable": True,
        "backend_session_id": THREAD_ID, "backend_route_id": "zero",
        "turn_id": TURN_ID,
    }


def stored_checkpoint(scheduler, execution_id):
    with scheduler.changes.connect() as connection:
        row = connection.execute(
            'SELECT checkpoint_json FROM executions WHERE execution_id = %s',
            (execution_id,),
        ).fetchone()
    return json_value(row[0] or "{}")


def invoke_backend(checkpoint, *, cancelled=False, interrupted_turn=TURN_ID, completed=False, goal_status=""):
    client = mock.Mock()
    client.resume_turn.side_effect = CodexTurnInterrupted(THREAD_ID, interrupted_turn)
    client.read_turn.return_value = {"id": interrupted_turn, "status": "interrupted", "items": []}
    client.run_turn.return_value = mock.Mock(
        response="finished", thread_id=THREAD_ID, turn_id="turn-after-update",
        token_usage={}, goal=None,
    )
    def accept_turn(*_args, **kwargs):
        kwargs["turn_started_callback"]("turn-after-update")
        return client.run_turn.return_value
    client.run_turn.side_effect = accept_turn
    if completed:
        client.resume_turn.side_effect = None
        client.resume_turn.return_value = client.run_turn.return_value
    if goal_status:
        client.request.return_value = {"goal": {"status": goal_status}}
        client.run_goal.return_value = client.run_turn.return_value
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="original task", service_type="agent_session",
        provider="codex", operation="turn", cwd="/tmp",
        runtime_options=({"goal": {"action": "set", "objective": "finish work"}} if goal_status else {}),
        session=SessionOptions(mode="persistent", binding_id="planned-handover", backend_route_id="zero"),
    )
    invocation = backend_contracts.BackendInvocation(
        request=request,
        session=RuntimeSession(
            mode="persistent", binding_id=request.session.binding_id,
            backend_session_id=THREAD_ID, backend_route_id="zero",
            is_new_backend_session=False,
        ),
        user_prompt=request.prompt, system_context="", attach_system_context=False,
        is_new_backend_session=False, recovery_checkpoint=checkpoint,
    )
    events = []
    recovery = []
    context = backend_contracts.BackendContext(
        emit_event=lambda kind, payload: events.append((kind, payload)),
        cancellation_requested=lambda: cancelled,
        set_interrupt_target=lambda *_args: None,
        set_provider_recovery_state=recovery.append,
    )
    result = codex_backend.CodexBackend(client_factory=lambda _socket: client).execute(invocation, context)
    return result, client, events, recovery
