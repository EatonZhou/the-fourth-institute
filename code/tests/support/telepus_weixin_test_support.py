"""Shared test fixtures for telepus weixin."""

import json
from urllib.parse import urlsplit
import pytest
from management_portal.features.telepus.router_core import RouterCore
from management_portal.features.telepus.router_store import RouterStore
from management_portal.features.telepus.weixin_adapter import WeixinAdapter
from management_portal.features.telepus.weixin_binding import WeixinBinding
from management_portal.features.telepus.weixin_client import WeixinClient
from tests.support.telepus_bridge_support import ACTOR, FakePortal, telepus_schema


ACCOUNT = dict(portal_actor=ACTOR, ilink_bot_id='bot', ilink_user_id='scanner',
               bot_token='test-private-token', baseurl='https://ilinkai.weixin.qq.com')


class ILinkServer:
    def __init__(self):
        self.messages, self.sent, self.requests, self.statuses = [], [], [], []
        self.reject, self.server_id, self.encrypted = 0, 2**64 - 1, b''

    def __call__(self, url, method, headers, body, timeout):
        uri = urlsplit(url)
        payload = json.loads(body) if body and headers.get('Content-Type') == 'application/json' else {}
        self.requests.append((uri, method, headers, payload))
        operation = uri.path.rsplit('/', 1)[-1]
        if operation == 'get_bot_qrcode':
            assert payload == {'local_token_list': []}
            result = dict(qrcode='test-private-qr', qrcode_img_content='https://weixin.qq.com/bind/test')
        elif operation == 'get_qrcode_status':
            result = self.statuses.pop(0)
        elif operation == 'getupdates':
            result = dict(msgs=self.messages, get_updates_buf='cursor')
            self.messages = []
        elif operation == 'sendmessage':
            assert headers['Authorization'] == 'Bearer test-private-token'
            assert payload['base_info']['channel_version'].startswith('3.0.0/tfi-telepus-')
            if self.reject:
                return json.dumps({'ret': self.reject}).encode(), {}
            self.sent.append(payload['msg'])
            result = {'message_id': self.server_id}
            self.server_id -= 1
        elif operation == 'getconfig':
            result = {'typing_ticket': 'ticket'}
        elif operation == 'getuploadurl':
            self.key = bytes.fromhex(payload['aeskey'])
            result = {'upload_param': 'test-upload'}
        elif operation == 'upload':
            self.encrypted = body
            return b'', {'x-encrypted-param': 'test-download'}
        elif operation == 'download':
            return self.encrypted, {}
        else:
            result = {}
        return json.dumps({'ret': 0, **result}).encode(), {}


@pytest.fixture
def bridge(telepus_schema):
    store = RouterStore(telepus_schema)
    store.init_schema()
    server, portal = ILinkServer(), FakePortal()
    factory = lambda account=None: WeixinClient(account, transport=server)
    adapter = WeixinAdapter(RouterCore(store=store, portal=portal), client_factory=factory)
    adapter.store.save_account(ACTOR, ACCOUNT)
    return adapter, server, portal, WeixinBinding(store, factory)


def incoming(adapter, server, text='hello', message_id=1, sender='scanner', reference=None):
    item = {'type': 1, 'text_item': {'text': text}}
    if reference:
        item['ref_msg'] = {'svr_id': reference}
    server.messages = [dict(message_id=message_id, from_user_id=sender, message_type=1,
                            context_token='test-context', item_list=[item])]
    adapter.poll_once(ACTOR)
