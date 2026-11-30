"""Shared test fixtures for telepus mention reply."""

from tests.support.telepus_bridge_support import ACTOR


def deliver(r, reference, text='REPLY PRIVATE TEXT', images=False, message_id=900):
    item = {'type': 1, 'text_item': {'text': text}, 'ref_msg': reference}
    r.server.messages = [{'message_id': message_id, 'message_type': 1, 'from_user_id': 'scanner',
        'context_token': 'context', 'item_list': [item] + ([{'type': 2, 'image_item': {}}] if images else [])}]
    r.adapter.poll_once(ACTOR)


def sent_text(r):
    return r.server.sent[-1]['item_list'][0]['text_item']['text']
