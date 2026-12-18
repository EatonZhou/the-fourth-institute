"""Routing policy for Family facades."""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Mapping

from management_common.actor_identity import canonical_actor_id, same_actor
from management_common.async_questions import answered_set
from management_common.principal.principal_core import message_quote
from management_common.resident_handoff_cards import selected_card

from .. import personal_history
from ..domain_ports import resident_domain_port
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import execution_provider as resident_execution_provider
from ..resident import lineage as resident_lineage
from ..resident import record_domain as resident_record_domain
from ..state_store import get_lineage_data_store
from . import chat_storage
from .message_facts import message_time
from .relay_ledger import relay_sources_of
from .reply_lookup import relayed_reply
from .roster import (
    RESIDENT_REF,
    family_member_ids,
    family_steward_id,
    identities_of,
    is_facade,
    is_relay_target,
)


def _quoted_owner(facade: Mapping[str, Any], quoted_id: str) -> str:
    """The member of this Family a quoted message belongs to; "" when it belongs to none.

    A request quoted from this facade - the sender's own included - belongs to
    no member: the member that took it may have been the wrong one, so the
    Router chooses again with the quoted text.
    """

    facade_id = resident_lineage.resident_id(facade)
    stored = resident_conversation_stream.get_repository().message(facade_id, quoted_id)
    if stored is None:
        historical = personal_history.message(facade, quoted_id)
        if historical is not None:
            return historical["family_history"]["resident_id"]
        # A member reply shown here goes back to the member of this Family that took its request.
        found = relayed_reply(facade, quoted_id)
        return str(found["member_id"]) if found else ""
    return outward_quote_owner(facade, stored)


def outward_quote_owner(facade: Mapping[str, Any], stored: Mapping[str, Any]) -> str:
    initiator = (stored.get("origin") or {}).get("initiated_by") or {}
    if stored.get("role") != "agent" or not stored.get("recipients") or initiator.get("kind") != "resident":
        return ""
    # A message a member sent out through the facade goes back to the member
    # of this Family that holds its writer: the writer, or its inner facade.
    # The steward asks the owner for decisions the same way, and hears the answer (decision_15f7df737ed5).
    takers = family_member_ids(facade) | {family_steward_id(facade)} - {""}
    return next((item for item in identities_of(str(initiator.get("id") or "")) if item in takers), "")


def answers_steward(facade: Mapping[str, Any], message: Mapping[str, Any] | None) -> bool:
    """Whether a facade request quotes a message this Family's steward sent, and so goes to the steward."""

    steward_id = family_steward_id(facade)
    return bool(steward_id) and quoted_member(facade, message) == steward_id


def quoted_member(facade: Mapping[str, Any], message: Mapping[str, Any] | None) -> str:
    """The member a request that quotes a message goes to directly; "" when the Router chooses as usual.

    A quote of a member's reply or of a message a member sent out through the
    facade goes to the member that wrote it, without the Router's model
    (decision_44cf587c1721); a quote of a request, the sender's own included,
    is routed as usual.  A member that left the Family, was deleted or cannot
    read the request's images or files is passed over.
    """

    if not facade or not isinstance(message, Mapping):
        return ""
    quoted_id = str(message_quote(message).get("message_id") or "")
    sources = None
    if not quoted_id:
        sources = relay_sources_of(resident_lineage.resident_id(facade), str(message.get("message_id") or ""))
        if not sources:
            return ""
    if not is_facade(facade):
        return ""
    member_id = _quoted_owner(facade, quoted_id) if quoted_id else ""
    if not member_id:
        # Inner conversations may hold only the quote's excerpt. Resolve the
        # original outward record through accepted, persisted relay links,
        # never through caller-supplied text or an unverified business_ref.
        repository = resident_conversation_stream.get_repository()
        for holder, source_id in sources or relay_sources_of(
                resident_lineage.resident_id(facade), str(message.get("message_id") or "")):
            original = repository.message(holder, source_id) or {}
            if (original.get("author_id") != message.get("author_id")
                    or original.get("content_parts") != message.get("content_parts")):
                break
            source_quote = str(message_quote(original).get("message_id") or "")
            outward = repository.message(holder, source_quote) if source_quote else None
            if outward:
                member_id = outward_quote_owner(facade, outward)
                if member_id:
                    break
    if not is_relay_target(facade, member_id):
        return ""
    return member_id if _can_take(member_id, message) else ""


CONTINUATION_SECONDS = 4 * 3600


def continued_member(facade: Mapping[str, Any], message: Mapping[str, Any] | None) -> str:
    """The member a Resident's next request goes to without the Router; "" when the Router chooses as usual.

    A Resident outside the Family that sends the facade request after request
    keeps working with the member that took its latest one (decision_44cf587c1721):
    the Router chose that member again for such senders almost every time.
    People change subjects too often for this, so their requests, and any
    request with a quote, are routed as usual.  The sender's latest relayed
    request decides: one the steward took was organization work, and one older
    than ``CONTINUATION_SECONDS``, or whose member left the Family or cannot
    read this request's images or files, leaves the choice to the Router.
    Only relays made before this request arrived count, so the answer does not
    change while the request waits.
    """

    if not isinstance(message, Mapping) or message_quote(message).get("message_id"):
        return ""
    author_id = canonical_actor_id(str(message.get("author_id") or ""))
    if not RESIDENT_REF.fullmatch(author_id) or not is_facade(facade):
        return ""
    members = family_member_ids(facade)
    if author_id in members | {family_steward_id(facade)}:
        return ""
    arrived = message_time(message.get("created_at"))
    if arrived is None:
        return ""
    message_id = str(message.get("message_id") or "")
    facade_id = resident_lineage.resident_id(facade)
    recent = get_lineage_data_store().family_relays.recent_links(
        facade_id, since=arrived - timedelta(seconds=CONTINUATION_SECONDS), until=arrived)
    repository = resident_conversation_stream.get_repository()
    for source_id, link in recent.items():
        if source_id == message_id:
            continue
        if not same_actor((repository.message(facade_id, source_id) or {}).get("author_id"), author_id):
            continue
        member_id = str(link.get("resident_id") or "")
        return member_id if member_id in members and _can_take(member_id, message) else ""
    return ""


def routing_snapshot(facade, message):
    """The author's routing policy frozen once on admission, before the Router runs."""
    with get_lineage_data_store().database.read() as connection:
        return chat_storage.read_snapshot(connection, facade['resident_id'], message['message_id'])


def projected_targets(facade, messages):
    """Unquoted requests can inherit a quote only through an accepted incoming relay."""
    if not messages:
        return {}
    owner = resident_lineage.resident_id(facade)
    selected = [message["message_id"] for message in messages]
    store = get_lineage_data_store()
    incoming = store.family_relays.incoming_inputs(owner, selected)
    with store.database.read() as connection:
        policies = chat_storage.read_snapshots(connection, owner, selected)
    hops = {}
    targets = {}
    for message in messages:
        mid = message["message_id"]
        quoted = quoted_member(facade, message) if mid in incoming or message_quote(message).get("message_id") else ""
        if selected_card(message) and not quoted:
            targets[mid] = None
            continue
        targets[mid] = _select_target(facade, message, quoted, projection=True, policy=policies[mid], hops=hops)
    return targets


def solo_route(facade, solo):
    from . import chat_storage as family_chat_storage
    with get_lineage_data_store().database.read() as c:
        return family_chat_storage.solo_hop(c, facade['resident_id'], solo) or solo


def is_solo_target(facade, message, member_id):
    if (message.get("role") != "user" or answered_set(message) or selected_card(message)
            or resident_domain_port.is_personal_mobile_message(facade, message)):
        return False
    solo = routing_snapshot(facade, message)["solo_member_id"]
    if not solo:
        return False

    return solo_route(facade, solo) == member_id


def direct_member(facade, message, *, projection=False):
    """The member selected by Solo, an explicit quote or continuation; "" for the Router."""
    quoted = quoted_member(facade, message)
    if selected_card(message) and not quoted:
        raise ValueError("原卡片的发出成员已不可用，未重新路由")
    return _select_target(facade, message, quoted, projection=projection)


def _select_target(facade, message, quoted, *, projection, policy=None, hops=None):
    if resident_domain_port.is_personal_mobile_message(facade, message):
        if projection:
            return quoted or resident_domain_port.personal_mobile_member(facade)
        phone = resident_domain_port.ensure_personal_mobile_member(facade, message['author_id'])
        return quoted or phone
    if policy is None:
        policy = routing_snapshot(facade, message)
    # Answer cards keep their original execution's reply path.
    if quoted and (answered_set(message) or selected_card(message)):
        return quoted
    if solo := policy["solo_member_id"]:
        if hops is None:
            return solo_route(facade, solo)
        if solo not in hops:
            hops[solo] = solo_route(facade, solo)
        return hops[solo]
    if quoted:
        return quoted
    continued = continued_member(facade, message)
    return continued if continued not in policy['muted_member_ids'] else ''


def _can_take(member_id: str, message: Mapping[str, Any]) -> bool:
    """Whether a member still exists and can read the request's images and files."""

    record = resident_record_domain.find_resident_for_admission(member_id)
    if not record:
        return False
    capabilities = resident_execution_provider.provider_for(record).capabilities
    kinds = {
        str(part.get("type") or "") for part in message.get("content_parts") or [] if isinstance(part, Mapping)
    }
    return not (("image" in kinds and not resident_execution_provider.accepts_images(capabilities)) or ("file" in kinds and not capabilities.local_tools))
