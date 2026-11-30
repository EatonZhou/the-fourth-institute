"""Shared test fixtures for family route restore."""

from types import SimpleNamespace
import pytest
from management_portal.society_service import family_facade, resident_conversation_stream
from management_portal.society_service.domain_ports import execution_port
from tests.cases.isa_test_support import run
from tests.cases.family_recovery_test_support import _send
from tests.cases.family_reassign_test_support import family, _REAL_VALIDATE_RELAY


@pytest.fixture
def failed_route(family, monkeypatch):
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": []}))
    # Recovery creates its source outside the reassign fixture's synthetic marks.
    # Exercise actual source authorization, including withdrawal after recovery.
    monkeypatch.setattr(family_facade, "validate_relay", _REAL_VALIDATE_RELAY)
    root = _send(family, "显示阶段进展数量，保留原消息")
    repo = resident_conversation_stream.get_repository()
    repo.set_input_state(family["facade"], root, "failed", error={"message": "缺少 message.data.target"})
    return root, repo


def _requeue(family, root, *, actor="sample_admin", **extra):
    return run("RequeueMessage", {"resident_id": family["facade"], "message_id": root, **extra}, actor=actor)
