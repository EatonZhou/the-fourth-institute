"""Deliver an already addressed facade input through ordinary relay admission.

No model or program chooses a target here. The accepted routing snapshot and
current membership determine it; the relay owner still decides acceptance.
"""
from __future__ import annotations

import logging

LOGGER = logging.getLogger(__name__)


def deliver(record, message_id, actor):
    from . import facade as family_facade; from .. import relay_domain; from ..resident import conversation_stream as resident_conversation_stream

    rid = record['resident_id']
    repository = resident_conversation_stream.get_repository()
    if repository.input_state(rid, message_id).get('state') != 'queued':
        return
    if message_id in family_facade.relay_links(record, [message_id]):
        return
    message = repository.message(rid, message_id)
    if not message:
        return
    from ..lineage.message_events import relay_depth
    if relay_depth(rid, message_id, repository.message_business_ref) >= family_facade.MAX_RELAY_HOPS:
        raise ValueError('经过的门面数超过上限')
    target = family_facade.direct_member(record, message)
    if not target:
        return
    if relay_domain.target_status(record, target)["status"] == "unavailable":
        return  # The arrival Effect handles unavailable members.
    return relay_domain.relay_message(rid, message_id, target, actor)


def resume(record, message_id, actor):
    """A committed input survives a failed attempt; its arrival remains retryable."""
    try:
        return deliver(record, message_id, actor)
    except Exception:
        LOGGER.exception('Direct facade delivery remains pending: %s/%s', record['resident_id'], message_id)
        return None


def reconcile(resident_id, message_id, actor, *, family_id="", info=False, steward_id=""):
    """Resume only a committed arrival. Existing relay intents reconcile at the original target."""
    from ..resident import record_domain, conversation_stream
    from . import facade, recovery
    from .steward_notifications import family_steward_id
    from ..state_store import get_lineage_data_store

    record = record_domain.find_resident_for_admission(resident_id)
    if not facade.is_facade(record) or (family_id and (record.get("family") or {}).get("family_id") != family_id):
        return
    repo = conversation_stream.get_repository()
    message = repo.message(resident_id, message_id)
    if not message:
        return
    if info:
        if steward_id and family_steward_id(record) == steward_id:
            facade.forward_info(record, message, actor)
        return
    if repo.input_state(resident_id, message_id)["state"] != "queued":
        return
    pending = get_lineage_data_store().family_relays.get(
        record["lineage_id"], resident_id, messages=[message_id],
    ).get("pending_deliveries", {}).get(message_id)
    if pending:
        from .. import relay_domain
        outcome = relay_domain.reconcile_relay(resident_id, message_id, pending["member_id"], actor)
        return None if outcome else 30
    if not recovery.handle(record, message_id):
        from . import chat_storage
        db = get_lineage_data_store().database
        with db.read() as c:
            snapshot = chat_storage.read_snapshot(c, resident_id, message_id)
        if snapshot is None:
            # An old request has no frozen selection to authorize a new target.
            return 30
        outcome = deliver(record, message_id, actor)
        if outcome is None and facade.direct_member(record, message, projection=True):
            return 30
