"""Shared test fixtures for home report quality."""

import hashlib
import json
import pytest
from management_portal.features.home_report import review as review
from management_portal.features.home_report.home_explanation_review import ReviewService, AuthoringService
from tests.support.home_report_persistence_test_support import reports, RID, TARGET


RESPONSIBLE='resident_123456789abe'


ORIGIN={'resident_id':RESPONSIBLE,'message_id':'msg_123456789abe','fence_index':0}


INTENT={'action':'open','view':'report','target':TARGET}


KEY='home-message/v1:'+hashlib.sha256(json.dumps([RESPONSIBLE,ORIGIN['message_id'],0,INTENT],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


MESSAGE='```portal-home-display\n'+json.dumps({'protocol':'portal-home-display/v1','request_id':'formal-request','version':1,**INTENT})+'\n```'


@pytest.fixture
def auditing(reports, tmp_path, monkeypatch):
    store, state = reports
    original_read=store.read
    def read(name,args):
        if name=='GetMessage' and args=={'resident_id':RESPONSIBLE,'message_id':ORIGIN['message_id']}:
            if state.get('origin_denied'): raise PermissionError('author message revoked')
            return {'message':{'message_id':ORIGIN['message_id'],'role':state.get('origin_role','assistant'),
                               'content_parts':[{'type':'text','text':state.get('origin_text',MESSAGE)}]}}
        return original_read(name,args)
    store.read=read
    original_authorize=store.authorize
    store.authorize=lambda actor,operation,identifier: original_authorize('alice' if actor==RESPONSIBLE else actor,operation,identifier)
    calls = []
    evidence = b'Actual component inspection evidence in an isolated contract test'
    class Resources:
        def resolve(self, address, *, actor):
            if state.get('review_denied'):
                raise PermissionError('review source revoked')
            return {'address': address}
        def read_content(self, address, *, actor, max_bytes):
            self.resolve(address, actor=actor)
            if address == 'workspace_123456789abc/file/evidence.md':
                return evidence, 'text/plain', {}
            name = address.split('/file/')[1]
            number = int(address.split('/revision/')[1].split('/')[0])
            return store.file(RID, number, name, 'alice')[0].read_bytes(), '', {}
    def call(actor, instruction, args, key=''):
        calls.append((actor,instruction,args,key))
        if instruction == 'DeliverMessage':
            if state.get('submit_failed'): raise PermissionError('not permitted')
            return {'message_id':'msg_review'}
        if instruction == 'DeliverUserMessage':
            # Review feedback to the requesting User.
            return {'message_id':'msg_feedback'}
        raise AssertionError(instruction)
    def ensure(resident_id, actor, *, kind, reviewer_id=''):
        return {'family_id': 'fbi_111111111111', 'lineage_id': 'lineage_111111111111',
                'reviewer_id': reviewer_id or 'resident_123456789abd',
                'reviewers': {'page': 'resident_123456789abd', 'video': 'resident_123456789abd'}}
    service = ReviewService(root=tmp_path/'reviews', resources=Resources(), call=call, ensure=ensure)
    authoring = AuthoringService(root=tmp_path/'authoring', resources=Resources(), call=call, ensure=ensure)
    monkeypatch.setattr(review,'ReviewService',lambda:service)
    monkeypatch.setattr(review,'AuthoringService',lambda:authoring)
    return service, calls, [{'address':'workspace_123456789abc/file/evidence.md','sha256':hashlib.sha256(evidence).hexdigest()}]


def create(store, level):
    from tests.support.historical_report_support import seed_historical_report
    from management_portal.features.home_report.store import ORIGINS
    payload = {'target': TARGET, 'origin_key': KEY, 'origin_context': ORIGIN, 'quality': level}
    if not store.registry.get(ORIGINS, store.origin_id('alice', KEY)):
        seed_historical_report(store, RID, payload)
    return store.reopen_origin(payload, 'alice')
