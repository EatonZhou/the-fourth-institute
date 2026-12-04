"""Read-only fixture checks using the same reader and history window as native Chat."""
import re
from hashlib import sha256
from itertools import chain
from pathlib import Path

from management_common.resource.lifecycle import LifecycleStore
from .compatibility import test_actor


def _identity(message):
    return message['message_id']


def _text(message):
    return '\n'.join(part['text'] for part in message.get('content_parts', ())
                     if part.get('type') == 'text' and isinstance(part.get('text'), str))


def _older_pages(instruction, resident_id, first):
    cursor = first.get('next_cursor')
    seen = set()
    while cursor:
        if cursor in seen:
            raise ValueError('Repeated ListMessages cursor')
        seen.add(cursor)
        page = instruction('ListMessages', {'resident_id': resident_id, 'cursor': cursor})
        yield page
        cursor = page.get('next_cursor')


def older_exchange(instruction, resident_id, first, *, input_id, reply_id, query):
    """first is the unmodified GetConversation response used by this browser's first paint."""
    if first['resident']['resident_id'] != resident_id:
        raise ValueError('Wrong Chat snapshot')
    if not input_id or not reply_id or input_id == reply_id or not query.strip():
        raise ValueError('Expected an exact input, reply and search text')
    wanted = {input_id, reply_id}
    recent = {_identity(m) for m in first['messages']}
    if wanted & recent:
        return {'ready': False, 'reason': 'exchange_on_first_page'}
    found = {}
    for page in _older_pages(instruction, resident_id, first):
        found.update((_identity(m), m) for m in page['messages'] if _identity(m) in wanted)
        if set(found) == wanted:
            break
    if set(found) != wanted:
        return {'ready': False, 'reason': 'no_verified_older_exchange'}
    question, answer = found[input_id], found[reply_id]
    state = instruction('GetInputState', {'resident_id': resident_id, 'message_id': input_id})['input_state']
    if (question['role'] != 'user' or answer['role'] != 'agent' or not _text(question).strip()
            or not _text(answer).strip() or reply_id not in state.get('reply_message_ids', ())
            or not any(query.casefold() in _text(m).casefold() for m in (question, answer))):
        return {'ready': False, 'reason': 'content_or_reply_mismatch'}
    return {'ready': True, 'resident_id': resident_id, 'input_id': input_id, 'reply_id': reply_id,
            'first_next_cursor': first['next_cursor']}


def _has_visible_body(message):
    if _text(message).strip():
        return True
    return any(part.get('type') in {'file', 'image'} and any(
        part.get(key) for key in ('file_reference', 'upload_id', 'source', 'path', 'url')
    ) for part in message.get('content_parts', ()))


def disposable_history(evidence_dir, resident_id, instruction, *, run_id):
    """Bind an existing message only on the original Case's allocated Resident."""
    root = Path(evidence_dir).resolve()
    scope_id = sha256(str(root).encode()).hexdigest()
    store = LifecycleStore()
    scope = store.scope(scope_id)
    if (not re.fullmatch(r'resident_[0-9a-f]{12}', resident_id) or not scope
            or scope['actor'] != test_actor() or scope['run_id'] != run_id
            or scope['case_id'] != 'test_d4a347ab577e'
            or scope['state'] != 'open' or resident_id not in store.pending(scope_id)):
        raise ValueError('Fork menu fixture requires a pending Resident allocation in this Case')
    snapshot = instruction('GetConversation', {'resident_id': resident_id})
    if snapshot['resident']['resident_id'] != resident_id:
        raise ValueError('Wrong Resident in conversation response')
    for page in chain((snapshot,), _older_pages(instruction, resident_id, snapshot)):
        for m in reversed(page['messages']):
            mid = _identity(m)
            if mid and m.get('role') in {'user', 'agent'} and _has_visible_body(m):
                item = instruction('GetMessage', {'resident_id': resident_id, 'message_id': mid})['message']
                if (_identity(item) != mid or item.get('role') != m['role']
                        or item['content_parts'] != m['content_parts']):
                    raise ValueError('Selected history changed')
                return {'ready': True, 'scope_id': scope_id, 'resident_id': resident_id, 'message_id': mid}
    return {'ready': False, 'reason': 'no_readable_message', 'resident_id': resident_id}
