"""Shared test fixtures for home report persistence."""

import time
import pytest
from management_portal.features.home_report.store import ReportStore
from management_portal.features.home_report.media import FILES
from tests.support.historical_report_support import seed_historical_report


RID = 'report_123456789abc'


TARGET = {'kind':'task','id':'resident_123456789abc/msg_123456789abc'}


KEY = 'home-request/v1:12345678-1234-1234-1234-123456789abc'


@pytest.fixture
def reports(tmp_path):
    state = {'body':'核对输入与产物','deny':False,'deny_report':False,'reads':0}
    def read(name,args):
        state['reads'] += 1
        if state['deny']:
            raise PermissionError('source revoked')
        if name == 'GetMessage':
            return {'message':{'content_parts':[{'type':'text','text':state['body']}]}}
        if name == 'GetInputState':
            return {'input_state':{'state':'pending'}}
        raise AssertionError(name)
    def authorize(actor, operation, identifier):
        if state['deny_report'] or actor != 'alice':
            raise PermissionError('report denied')
    return ReportStore(root=tmp_path/'reports',authorize=authorize,read=read),state


def create(store, key=KEY, identifier=RID):
    """Install a historical snapshot, then exercise current public readers."""
    seed_historical_report(store, identifier, {'target': TARGET, 'origin_key': key})
    return store.response(identifier, 'alice')


def renderer(report,directory):
    for filename in FILES:
        (directory / filename).write_bytes((filename+report['version']).encode())
    return {'duration':1,'chapters':[],'transcript':'测试音轨接口','generation_seconds':0.01}


def wait_ready(media, quality='medium'):
    for _ in range(300):
        result = media.status(RID,1,'alice',quality=quality)
        if result and result['status'] != 'pending':
            assert result['status'] == 'ready',result
            return result
        time.sleep(.01)
    pytest.fail('media did not complete')
