"""Raise the viewer's alert on new Resident results, with the event that brings them."""
from __future__ import annotations

from dataclasses import dataclass

from ..family.relay_marks import parse_relay_mark
from ..domain_ports import family_relay_port
from management_common.principal.principal_core import actor_principal, message_recipients
from management_common.state import reads as conversation_receipt_store

from . import conversation_records as resident_conversation_records


@dataclass
class Settlement:
    """Ephemeral reply and addressing facts shared by all events of a transition."""

    replies: dict[str, list[str]]
    headers: dict[str, dict]


def settlement(messages, connection, resident_id, message_ids, state):
    finals, headers = messages.delivery_facts(connection, resident_id, message_ids, settlement=True)
    replies = {mid: resident_conversation_records.final_reply(state, finals.get(mid)) for mid in message_ids}
    return Settlement(replies, headers)


def project_event(repository, connection, event, *, settling=None, message=None):
    """Reuse the current transition's reply selection without persisting it in events."""

    kind, resident_id = event['event_type'], event['resident_id']
    payload = event['payload']
    if kind == resident_conversation_records.MESSAGE_UPDATED and payload.get('question_card_closed'):
        return
    key = 'resident:' + resident_id
    if kind == resident_conversation_records.CONTEXT_CLEARED:
        conversation_receipt_store.catch_up(connection, key)
        return
    value = payload.get('input_state') or {}
    if kind in {resident_conversation_records.MESSAGE_APPENDED, resident_conversation_records.MESSAGE_UPDATED}:
        header = payload.get('message') or {}
        message_id = str(header.get('message_id') or '')
        if not message_id:
            return
        if message is None:
            if settling is not None:
                headers = settling.headers
            else:
                _, headers = repository.messages.delivery_facts(connection, resident_id, [message_id])
            message = headers.get(message_id, {})
        recipients = message_recipients(message)
        conversation_receipt_store.alert(connection, [
            recipient['id'] for recipient in recipients
            if recipient['kind'] in {'user', 'resident'}
        ], key, message_id)
        request_id = str(message.get('reply_to_message_id') or '')
        # A footer refresh during settlement is followed by the input event
        # in this transaction. Only that event raises the sender's outcome.
        if not request_id or (settling is not None and request_id in settling.replies):
            return
        row = connection.execute(
            'SELECT * FROM conversation_input_states WHERE resident_id=%s AND message_id=%s',
            (resident_id, request_id),
        ).fetchone()
        value = resident_conversation_records.input_state_value(row) if row else {}
    elif kind != resident_conversation_records.INPUT_STATE_CHANGED or 'work' in value:
        # A work-only publication repeats the delivery state for readers.
        # The input transition and the reply each raise their own alerts.
        return
    if value.get('state') not in resident_conversation_records.TERMINAL_INPUT_STATES:
        return
    request_id = value['message_id']
    if settling is None or request_id not in settling.replies:
        # A late reply or verified change needs a fresh selection.
        settling = settlement(repository.messages, connection, resident_id, [request_id], value['state'])
    reply_ids = settling.replies[request_id]
    if value['state'] == 'completed':
        reply = settling.headers.get(reply_ids[-1], {}) if reply_ids else {}
        if not (reply.get('answer') and reply.get('role') == 'agent'
                and reply.get('reply_to_message_id') == request_id):
            return
    request = settling.headers.get(request_id, {})
    target, source_id = resident_id, request_id
    if parse_relay_mark(request.get('business_ref')):
        # Only the outermost verified request can be an original. A broken
        # link or a chain cut short at the hop limit cannot name a recipient.
        sources = family_relay_port.relay_sources_of(resident_id, request_id)
        if not sources:
            return
        target, source_id = sources[-1]
        _, headers = repository.messages.delivery_facts(connection, target, [source_id])
        request = headers.get(source_id, {})
        if parse_relay_mark(request.get('business_ref')):
            return
    author = str(request.get('author_id') or '')
    sender = (request.get('origin') or {}).get('sender') or {}
    if not author or (sender.get('kind') or actor_principal(author).kind) not in {'user', 'resident'}:
        return
    # The reply is the event; an outcome without one is the Input's own.
    # Its time is the outcome's, as the conversation summary reports it.
    ref = reply_ids[-1] if reply_ids else f"resident-input-terminal:{source_id}:{value['state']}"
    conversation_receipt_store.alert(connection, [author], 'resident:' + target, ref, at=value.get('updated_at'))
