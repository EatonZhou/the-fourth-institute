"""Admission, cancellation and transport errors preserve caller-visible semantics.

:module: spec.design-governance
:importance: P2
"""
from management_portal.society_service import relay_domain
from unittest.mock import MagicMock

import pytest

from management_portal.hatg.catalog import declaration
from management_portal.society_service import transport
from management_portal.society_service.family import facade as family_facade
from management_portal.society_service.resident.message_contract import derived_message_identity
from management_portal.society_service.errors import SocietyServiceBusy, SocietyServiceUnavailable
from tests.support.family_quota_test_support import quota_family, owners, team, ACTOR, _account, _record  # noqa: F401
from tests.support.rpc_test_support import socket_rpc_authenticator


def test_required_shared_state_accepts_empty_json_string():
    """共享状态必填值接受空 JSON 字符串"""
    declaration("UpdateSharedState").validate_arguments({"lineage_id": "lineage_123456789012", "key": "x", "value": ""})
    declaration("UpdateSharedState").validate_arguments({"lineage_id": "lineage_123456789012", "key": "x", "expected_value": "", "value": "next"})


@pytest.mark.parametrize("stage,error", [("connect", TimeoutError("full backlog")),
                                         ("connect", ConnectionRefusedError("offline")),
                                         ("sendall", TimeoutError("partial send")),
                                         ("readline", TimeoutError("response delayed"))])
def test_socket_failure_distinguishes_unsent_requests(monkeypatch, tmp_path, socket_rpc_authenticator, stage, error):
    """套接字故障按请求是否已发送区分提交状态与重试"""
    path = tmp_path / "lineage.sock"
    socket_rpc_authenticator(path)
    connection = MagicMock()
    stream = connection.makefile.return_value
    getattr(stream if stage == "readline" else connection, stage).side_effect = error
    from management_common import service_rpc
    def connect(endpoint, **kwargs):
        connection.connect(endpoint)
        return connection, endpoint
    monkeypatch.setattr(service_rpc, "connect_service", connect)
    expected = SocietyServiceUnavailable if stage == "connect" else SocietyServiceBusy
    with pytest.raises(expected) as caught:
        transport.SocietyServiceClient(path).health()
    assert caught.value.commit_state == ("not_committed" if stage == "connect" else "unknown")
    assert caught.value.retryable is (stage == "connect")
    if stage == "connect":
        connection.sendall.assert_not_called()


def test_withdrawal_during_delivery_keeps_request_cancelled(quota_family, monkeypatch):
    """投递过程中撤回请求后双方输入保持取消状态"""
    from management_portal.society_service import outward_messages; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    f = quota_family
    f.accounts[0] = _account("one", 90)
    deliver = outward_messages.deliver_to_resident

    def withdraw_then_deliver(*args, **kwargs):
        family_facade.withdraw_request(_record(f.facade), f.message, ACTOR, manager=False)
        return deliver(*args, **kwargs)

    monkeypatch.setattr(outward_messages, "deliver_to_resident", withdraw_then_deliver)
    with pytest.raises(PermissionError, match="来源已撤回"):
        relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)
    assert f.message not in family_facade.relay_links(_record(f.facade))
    repo = resident_conversation_stream.get_repository()
    assert repo.input_state(f.facade, f.message)["state"] == "cancelled"
    delivered = derived_message_identity("family-relay", f.facade, f.message, f.member)
    assert repo.message(f.member, delivered) is None
    with pytest.raises(KeyError):
        repo.input_state(f.member, delivered)
