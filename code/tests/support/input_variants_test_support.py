"""Shared test fixtures for input variants."""

from unittest.mock import Mock
from management_portal.execution.backend_contracts import BackendContext, BackendInvocation
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.input.variants import select_input_variant
from management_portal.execution.session.manager import RuntimeSession


def request(provider="kimi", **kwargs):
    values = dict(actor="sample_admin", prompt="FULL CONTENT", service_type="agent_session",
                  provider=provider, operation="turn", cwd="/task",
                  runtime_options={"tools": ["Read"], "permission_mode": "yolo"},
                  metadata={"input_variants": {
                      "version": 1, "path_prompt": "Read /authorized/paper.txt",
                      "materials": [{"identity": "workspace_test/file/paper.txt",
                                     "sha256": "a" * 64, "path": "/authorized/paper.txt"}],
                  }})
    values.update(kwargs)
    return ExecutionRequest.new(**values)


def session():
    return RuntimeSession("stateless", "", "", True)


def invocation(req=None, recovery=None):
    req = req or request()
    return BackendInvocation(req, session(), "PREFIX\n" + req.prompt + "\nSUFFIX",
                             "SYSTEM", True, True, recovery_checkpoint=recovery or {})


def context(save=None):
    return BackendContext(emit_event=Mock(), cancellation_requested=lambda: False,
                          set_interrupt_target=Mock(), input_variant_observer=save)
