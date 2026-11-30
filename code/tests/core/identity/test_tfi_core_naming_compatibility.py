"""Security readers preserve identity attribution and authority guards.

:module: platform.core
"""
import copy
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from management_common.principal import principal_core as principal; from management_common.resource import turn_artifacts as resource_turn_artifacts; from management_common import rpc_auth
from management_portal.hatg.contracts import InstructionCall, InstructionError
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.identity.portal_passkeys import PortalPasskeyStore
from management_portal.identity.portal_password_reset import PortalPasswordResetStore
from management_portal.identity.portal_two_factor import PortalTwoFactorStore


@pytest.mark.parametrize("tag", [None, "archive.message-origin.v9", "tfi.message-origin.v1", "tfi.message-origin.v2"])
def test_origin_and_operation_identity_validate_authority_independently_of_schema(tag):
    for origin in (principal.message_origin("alice", channel="weixin"), principal.mailbox_origin("alice")):
        origin.pop("schema")
        if tag is not None:
            origin["schema"] = tag
        original = copy.deepcopy(origin)
        assert principal.validate_message_origin(origin) == original == origin
        with pytest.raises(ValueError, match="producer"):
            principal.validate_message_origin({**origin, "producer": {"kind": "user", "id": "alice"}})
        with pytest.raises(ValueError, match="authenticated sender"):
            principal.message_attribution({"origin": origin, "author_id": "bob"})

    mailbox = principal.mailbox_origin("alice")
    mailbox.pop("initiated_by")
    with pytest.raises(ValueError, match="initiated_by"):
        principal.validate_message_origin(mailbox)
    with pytest.raises(ValueError, match="external channel"):
        principal.validate_message_origin({**principal.mailbox_origin("alice"), "channel": {"kind": "weixin"}})
    with pytest.raises(ValueError):
        principal.validate_message_origin({**mailbox, "sender": {"kind": "user", "id": "mailbox"}})

    expected = principal.OperationIdentity.for_actor("alice", initiated_by="bob")
    identity = expected.to_dict()
    identity.pop("schema")
    if tag is not None:
        identity["schema"] = tag
    original = copy.deepcopy(identity)
    assert principal.OperationIdentity.from_dict(identity) == expected
    assert identity == original
    with pytest.raises(ValueError, match="producer"):
        principal.OperationIdentity.from_dict({**identity, "producer": {"kind": "user", "id": "bob"}})


@pytest.mark.parametrize('prefix', ['archive', 'tfi'])
def test_call_preserves_authority_and_payload(prefix):
    call = {'schema': f'{prefix}.hatg-instruction.v2', 'instruction': 'GetResident',
            'arguments': {'resident_id': 'resident_111111111111'},
            'idempotency_key': 'frozen-key', 'expected_version': 'unchanged-token'}
    original = copy.deepcopy(call)
    untagged = {key: value for key, value in call.items() if key != 'schema'}
    parsed = InstructionCall.from_payload(untagged)
    assert InstructionCall.from_payload(call) == parsed
    assert parsed.arguments == call['arguments']
    assert parsed.idempotency_key == 'frozen-key'
    assert parsed.expected_version == 'unchanged-token'
    assert call == original
    for changes in ({'arguments': []}, {'caller': 'bob'}, {'expected_version': False}):
        with pytest.raises(InstructionError):
            InstructionCall.from_payload({**untagged, **changes})


def _signed_wire(tag, *, params=None):
    """Independent wire encoder: do not share the production signing helper."""
    key = b'compatibility-test-key-only-32-bytes'
    params = {'value': 'frozen'} if params is None else params
    auth = {'schema': tag, 'actor': 'alice', 'issued_at': 1000, 'nonce': 'nonce-1'}
    canonical = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    preimage = {**auth, 'method': 'read', 'params_sha256': hashlib.sha256(canonical(params)).hexdigest()}
    auth['signature'] = hmac.new(key, canonical(preimage), hashlib.sha256).hexdigest()
    return key, params, auth


@pytest.mark.parametrize('tag', ['archive.resource-rpc-auth.v2', 'tfi.resource-rpc-auth.v1'])
def test_rpc_uses_signed_schema_and_retains_tamper_expiry_replay_guards(tag, monkeypatch):
    """验证原签名标签、请求参数、有效期及重放保护。"""
    key, params, auth = _signed_wire(tag)
    original = copy.deepcopy(auth)
    assert rpc_auth.verify_rpc_auth(key, 'read', params, auth, now=1000) == ('alice', 'nonce-1', 1000)
    assert auth == original
    unsigned_label = {name: value for name, value in auth.items() if name != 'schema'}
    with pytest.raises(PermissionError):
        rpc_auth.verify_rpc_auth(key, 'read', params, unsigned_label, now=1000)
    for changes in ({'schema': 'modified'}, {'actor': 'bob'}, {'nonce': 'nonce-2'}, {'issued_at': 999}):
        with pytest.raises(PermissionError):
            rpc_auth.verify_rpc_auth(key, 'read', params, {**auth, **changes}, now=1000)
    for method, altered, now in [('write', params, 1000), ('read', {'value': 'changed'}, 1000), ('read', params, 1031)]:
        with pytest.raises(PermissionError):
            rpc_auth.verify_rpc_auth(key, method, altered, auth, now=now)
    monkeypatch.setattr(rpc_auth.time, 'time', lambda: 1000)
    receiver = rpc_auth.RpcAuthenticator(Path('/unused/test.sock'), key=key)
    assert receiver.authenticate('read', params, auth) == 'alice'
    with pytest.raises(PermissionError, match='replayed'):
        receiver.authenticate('read', params, auth)
    # New requests sign the canonical tag, covered by an independent encoder.
    assert rpc_auth.sign_rpc_auth(key, 'read', params, actor='alice', issued_at=1000, nonce='nonce-1') == _signed_wire('tfi.resource-rpc-auth.v1')[2]


@pytest.mark.parametrize("tag", [None, "archive.identity.v2", "tfi.identity.v1"])
@pytest.mark.parametrize("cls,field", [(PortalPasskeyStore, "users"),
    (PortalPasswordResetStore, "tokens"), (PortalTwoFactorStore, "users")])
def test_identity_store_read_is_nonwriting_and_keeps_shape_validation(tag, cls, field):
    record = {field: {"existing": {"opaque": "retained"}}}
    if tag is not None:
        record["schema"] = tag
    original = copy.deepcopy(record)
    store = object.__new__(cls)
    store.state = SimpleNamespace(read=lambda default: record)
    assert store._load() == original == record
    record[field] = []
    with pytest.raises(RuntimeError):
        store._load()
    record = []
    with pytest.raises(RuntimeError):
        store._load()


@pytest.mark.parametrize('tag', [None, 'archive.record.v9', 'tfi.record.v1'])
def test_access_reader_preserves_payload_and_rejects_invalid_fields(tag):
    """访问记录读取保留载荷并拒绝无效结构和未知字段"""
    store = object.__new__(PortalAccessStore)
    record = {'users': {}, 'updated_at': 'fixed-token'}
    if tag is not None:
        record["schema"] = tag
    original = copy.deepcopy(record)
    assert store._normalize(record)['updated_at'] == 'fixed-token' and record == original
    for changes in ({'users': []}, {'extra': True}):
        with pytest.raises(ValueError):
            store._normalize({**record, **changes})

    with pytest.raises(ValueError):
        store._normalize({key: value for key, value in record.items() if key != "updated_at"})


@pytest.mark.parametrize('tag', [None, 'archive.record.v9', 'tfi.record.v1'])
def test_resource_change_reader_keeps_execution_actor_and_frozen_text(tag):
    """资源变更读取保留冻结文本并核验执行者和执行 ID"""
    change = {'execution_id': 'execution-test', 'actor': 'alice',
              'change_id': 'change_test', 'resource_id': 'resource_test', 'address': 'resource_test',
              'path': 'test.txt', 'created_at': 'fixed',
              'before': {'version': 'v1', 'sha256': 'old-sha', 'text': 'before\n'},
              'after': {'version': 'v2', 'sha256': 'new-sha', 'text': 'after\n'}}
    if tag is not None:
        change["schema"] = tag
    original = copy.deepcopy(change)
    result = resource_turn_artifacts.content_part([change], execution_id='execution-test', actor='alice')
    assert '-before\n+after\n' in result['diff'] and change == original
    for changes in ({'actor': 'bob'}, {'execution_id': 'other'}):
        with pytest.raises(ValueError):
            resource_turn_artifacts.content_part([{**change, **changes}], execution_id='execution-test', actor='alice')
