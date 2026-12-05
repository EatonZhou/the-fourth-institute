"""New core envelopes and empty stores use TFI; historical inputs remain intact.

:module: platform.core
"""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from management_common.principal import principal_core as principal
from management_portal.hatg.contracts import InstructionCall, InstructionResult, InstructionError
from management_portal.runtime import service_invocation_contract as contract
from management_portal.identity.portal_passkeys import PortalPasskeyStore
from management_portal.identity.portal_password_reset import PortalPasswordResetStore
from management_portal.identity.portal_two_factor import PortalTwoFactorStore


def test_new_envelopes_keep_actor_and_idempotency_fields():
    origin = principal.message_origin('alice', initiated_by='bob')
    assert origin['schema'] == 'tfi.message-origin'
    assert origin['sender']['id'] == 'alice' and origin['initiated_by']['id'] == 'bob'
    grouped = principal.mailbox_origin('alice')
    assert grouped['schema'] == 'tfi.message-origin'
    assert grouped['sender'] == {'kind': 'mailbox', 'id': 'mailbox'}
    assert principal.OperationIdentity.for_actor('alice').to_dict()['schema'] == 'tfi.operation-identity'
    payload = {'schema': 'tfi.hatg-instruction', 'instruction': 'GetResident',
               'arguments': {'resident_id': 'resident_111111111111'}, 'idempotency_key': 'frozen',
               'expected_version': 'opaque-version'}
    original = deepcopy(payload)
    new = InstructionCall.from_payload(payload).to_payload()
    assert new == {**payload, 'schema': 'tfi.hatg-instruction'} and payload == original
    archived = {**payload, 'schema': 'archive.hatg-instruction.v2'}
    frozen = deepcopy(archived)
    assert InstructionCall.from_payload(archived).to_payload() == new
    assert archived == frozen
    for changes in ({'arguments': []}, {'idempotency_key': 17}, {'caller': 'forged'}):
        invalid = {**archived, **changes}
        before_invalid = deepcopy(invalid)
        with pytest.raises(InstructionError) as error:
            InstructionCall.from_payload(invalid)
        assert error.value.code == "instruction.invalid_arguments"
        assert invalid == before_invalid
    result = InstructionResult('inst_test', 'GetResident', 'committed', {'value': 'unchanged'}, replayed=True).to_payload()
    assert result['schema'] == 'tfi.hatg-instruction-result'
    assert result['replayed'] is True and result['result'] == {'value': 'unchanged'}


@pytest.mark.parametrize('cls,tag,field', [
    (PortalPasskeyStore, 'portal-passkeys', 'users'),
    (PortalPasswordResetStore, 'portal-password-resets', 'tokens'),
    (PortalTwoFactorStore, 'portal-two-factor', 'users'),
])
def test_empty_identity_store_uses_new_tag_and_existing_store_retains_bytes(cls, tag, field):
    store = object.__new__(cls)
    store.state = SimpleNamespace(read=lambda default: default)
    assert store._load() == {'schema': f'tfi.{tag}.v1', field: {}}
    record = {'schema': f'tfi.{tag}.v1', field: {'existing': {'opaque': 'retain'}}}
    before = json.dumps(record, sort_keys=True)
    store.state = SimpleNamespace(read=lambda default: record)
    assert store._load() == record
    assert json.dumps(record, sort_keys=True) == before
    record['schema'] = f'archive.{tag}.v1'
    archived = deepcopy(record)
    assert store._load() == archived and record == archived
    for invalid in ([], {}, {'schema': record['schema'], field: []},
                    {'schema': record['schema'], field: None}):
        before_invalid = deepcopy(invalid)
        store.state = SimpleNamespace(read=lambda default: invalid)
        with pytest.raises(RuntimeError):
            store._load()
        assert invalid == before_invalid


def test_default_plan_digest_uses_new_tag_and_accepts_frozen_old_preimage():
    identity = {'created_by': 'alice', 'surface': 'knowledge', 'search_id': 'search_test', 'run_generation': 1}
    batches = contract.batch_manifest(identity, ['one', 'two'])
    def wire(tag):
        return hashlib.sha256(json.dumps({'schema': tag, **identity, 'batches': batches},
            ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    assert contract.plan_fingerprint(identity, batches) == wire('tfi.service-invocation-plan')
    assert not contract.plan_fingerprint_matches(identity, batches, wire('archive.service-invocation-plan.v1'))
    assert not contract.plan_fingerprint_matches(identity, contract.batch_manifest(identity, ['changed', 'two']),
                                                 wire('archive.service-invocation-plan.v1'))


def test_replayed_origin_matches_converted_record_and_preserves_other_input_tags():
    for current, old in ((principal.message_origin("alice", channel="weixin"), "tfi.message-origin.v1"),
                         (principal.mailbox_origin("alice"), "tfi.message-origin.v2")):
        supplied = {**current, "schema": old}
        assert principal.message_attribution({"origin": supplied})["origin"] == current
        assert supplied["schema"] == old
        unrelated = {**current, "schema": "caller.tag"}
        assert principal.message_attribution({"origin": unrelated})["origin"] == unrelated
