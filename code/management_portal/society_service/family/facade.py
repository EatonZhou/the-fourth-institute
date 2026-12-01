"""Facade Residents: one external identity whose messages are relayed to members.

A facade is an ordinary Resident with registered relay targets. It never runs a turn: intake accepts each message with input state
``queued`` for routing. The relay delivers the
message to the chosen member with ``business_ref`` = ``<facade>/message/<id>``
(the relay mark).  The message enters the facade Conversation when it
arrives, so its sender sees it at once.  When the delivery commits, the facade
message is closed: its input state becomes ``completed`` and a relay link
records which member message carries it.  The facade Conversation
shown to external contacts is projected from these links like any Resident's
Conversation: each request keeps its sender, and the member replies follow as
the facade's own replies, naming the member that wrote them.  Member replies
are never copied into it.
"""
from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Mapping

from management_common.actor_identity import canonical_actor_id, same_actor
from management_common.async_questions import answered_set, question_answer_id, question_set
from management_common.clock import utc_now_iso
from management_portal.execution.chat.position_index import RELAYED_COPY_PATTERN

from .. import facade_members; from . import familize as family_familize, storage as family_storage; from ..resident import conversation_stream as resident_conversation_stream, lineage as resident_lineage, mailbox as resident_mailbox
from ..input_progress import event_input_ids, input_progress
from ..domain_ports import resident_domain_port
from ..state_store import get_lineage_data_store

# AgentData leaves these copies out of the Mailbox activity it keeps.
RELAY_REF = re.compile(RELAYED_COPY_PATTERN)
RESIDENT_REF = re.compile(r"^resident_[0-9a-f]{12}$")
MAX_PROJECTED_REPLIES = 20


def facade_configuration(record: Mapping[str, Any] | None) -> dict[str, Any]:
    family = (record or {}).get('family') or {}
    if family.get('role') != 'facade':
        return {}
    return {'family_id': family['family_id'],
            'previous_leader_id': family.get('previous_leader_id', '')}


def is_facade(record: Mapping[str, Any] | None) -> bool:
    return bool(record and not record.get("deleted_at") and relay_target_ids(record))


_membership_projection: ContextVar[dict[str, list[str]] | None] = ContextVar("facade_membership_projection", default=None)


@contextmanager
def membership_projection(resident_ids):
    """Share the canonical roster within one read-only status projection."""
    rosters = _membership_projection.get()
    token = None
    if rosters is None:
        rosters = {}
        token = _membership_projection.set(rosters)
    try:
        missing = list(dict.fromkeys(resident_id for resident_id in resident_ids if resident_id not in rosters))
        if missing:
            with get_lineage_data_store().database.read() as connection:
                rosters.update(facade_members.read_many(connection, missing))
        yield
    finally:
        if token is not None:
            _membership_projection.reset(token)


def relay_target_ids(facade: Mapping[str, Any]) -> list[str]:
    facade_id = str(facade.get("resident_id") or "")
    if not facade_id:
        return []
    rosters = _membership_projection.get()
    if rosters is not None and facade_id in rosters:
        return list(rosters[facade_id])
    with get_lineage_data_store().database.read() as connection:
        return facade_members.read(connection, facade_id)


def facade_ids(records: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Classify a batch from its authoritative relay rosters in one read."""
    with membership_projection(records):
        return {rid for rid, record in records.items() if is_facade(record)}


def changed_roster_facades(before: Mapping[str, Any] | None, after: Mapping[str, Any]) -> list[str]:
    """Chat snapshots subscribe to facade projections, not Lineage graph changes."""
    def rosters(lineage: Mapping[str, Any]) -> dict[str, tuple]:
        result = {}
        for block in lineage.get("function_blocks") or []:
            family = block.get("family") or {}
            facade = family.get("facade")
            if facade:
                result[facade] = (block["id"], family.get("title"), family.get("router"),
                                  family.get("steward"), tuple(sorted(family.get("members") or [])))
        return result

    old, new = rosters(before or {}), rosters(after)
    return sorted(facade for facade in old.keys() | new.keys() if old.get(facade) != new.get(facade))


def is_steward(record: Mapping[str, Any] | None) -> bool:
    return ((record or {}).get('family') or {}).get('role') == 'steward'


def is_operating_role(record: Mapping[str, Any] | None) -> bool:
    return ((record or {}).get('family') or {}).get('role') in {'router', 'steward'}


def is_own_steward(facade: Mapping[str, Any] | None, actor: object) -> bool:
    from ..resident import record_domain as resident_record_domain
    actor_id = str(actor or '').strip().lower()
    if not RESIDENT_REF.fullmatch(actor_id):
        return False
    record = resident_record_domain.find_resident(actor_id) or {}
    return is_steward(record) and bool((facade or {}).get('family')) and record['family']['family_id'] == facade['family']['family_id']


def relay_mark(facade_id: str, message_id: str) -> str:
    return f"{facade_id}/message/{message_id}"


def parse_relay_mark(business_ref: object) -> tuple[str, str] | None:
    match = RELAY_REF.fullmatch(str(business_ref or "").strip())
    return (match.group(1), match.group(2)) if match else None


def validate_relay(business_ref: object, actor: str) -> tuple[str, str] | None:
    """The facade message a delivery relays, checked before the delivery is accepted.

    Only the facade message's sender, its own steward, the facade itself (the Family Router
    runs as the Lineage runtime principal, which is the facade once a leader
    member is familized) or the facade's owner may relay it, so a relay never
    closes someone else's message.  Marks that do not point at a
    facade message are ordinary business references.
    """

    from ..resident import access as resident_access, record_domain as resident_record_domain

    source = parse_relay_mark(business_ref)
    if source is None:
        return None
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not is_facade(facade):
        return None
    message = resident_conversation_stream.get_repository().message(source[0], source[1])
    if message is None:
        raise KeyError("门面中没有这条消息")
    actor_id = canonical_actor_id(actor)
    if not (
        same_actor(message.get("author_id"), actor_id)
        or same_actor(source[0], actor_id)
        or is_own_steward(facade, actor_id)
        or resident_access.can_manage(facade, actor_id)
    ):
        raise PermissionError("只有门面消息的发送者、本 Family Steward、门面自身或能管理门面的身份可以转交这条消息")
    return source


MEMBER_SLOT = "members"


def family_members(facade: Mapping[str, Any]) -> list[str]:
    """Business routing members in stable order, excluding the Family Steward."""
    steward_id = family_steward_id(facade)
    return [member_id for member_id in relay_target_ids(facade) if member_id != steward_id]


def family_member_ids(facade: Mapping[str, Any]) -> set[str]:
    """Residents belonging to the facade's Family as members."""

    return set(family_members(facade))


def chat_presentation(facade: Mapping[str, Any]) -> dict[str, Any]:
    """What a facade's Chat says about its Family; empty for any other Resident.

    A facade never runs, so its Chat has no session of its own to show; until
    a message goes through it, the Chat says what the facade is and who is
    behind it.
    """

    if not is_facade(facade):
        return {}
    from ..resident import record_domain as resident_record_domain

    members = []
    for member_id in family_members(facade):
        member = resident_record_domain.find_resident(member_id) or {}
        members.append({"resident_id": member_id, "title": str(member.get("title") or member_id)})
    family_id = str(facade_configuration(facade).get("family_id") or "")
    if not family_id:
        return {
            "family_id": "",
            "title": str(facade.get("title") or resident_lineage.resident_id(facade)),
            "members": members,
            "nodes": [{**member, "role": "member"} for member in members],
            "lineage_id": resident_lineage.lineage_id(facade),
        }
    with get_lineage_data_store().database.read() as connection:
        roster = family_storage.roles_of(connection, family_id)
    from ..resident import catalog as resident_catalog
    from .owners import recipients
    role_ids = roster["router"] + roster["steward"]
    role_records = {r["resident_id"]: r for r in resident_catalog.get_catalog().get_many(role_ids)}
    has_contact = bool(recipients(facade, creator_only=True))
    roles = []
    for role in ("router", "steward"):
        for resident_id in roster[role] or [""]:
            record = role_records.get(resident_id) or {}
            from .quota import role_availability
            availability = (role_availability(record)
                            if record else {"status": "unavailable", "reason": "角色不存在"})
            roles.append({"resident_id": resident_id, "title": str(record.get("title") or resident_id or role), "role": role,
                          "availability": availability})
    roles.extend({**member, "role": "member"} for member in members)
    return {
        "family_id": family_id,
        "title": str(facade.get("title") or resident_lineage.resident_id(facade)),
        "members": members,
        "nodes": roles,
        "alert_contact": {"status": "configured" if has_contact else "missing"},
        "lineage_id": resident_lineage.lineage_id(facade),
    }


def family_steward_id(facade: Mapping[str, Any]) -> str:
    """The steward of the facade's Family, if it has one."""

    family_id = str(facade_configuration(facade).get("family_id") or "")
    if not family_id:
        return ""
    with get_lineage_data_store().database.read() as connection:
        stewards = family_storage.roles_of(connection, family_id)["steward"]
    return stewards[0] if stewards else ""


def info_forward_message_id(facade_id: str, info_message_id: str) -> str:
    """The steward's copy of one facade info; forwarding it again changes nothing."""

    import hashlib

    digest = hashlib.sha256(f"family-info\0{facade_id}\0{info_message_id}".encode("utf-8")).hexdigest()
    return "msg_" + digest[:32]


def tell_steward(facade_id: str, steward_id: str, initiated_by: str, content: str, **options: Any) -> dict[str, Any]:
    """Send a Family-internal note to the steward as the facade (decision_44cf587c1721).

    The Family shows the outside one identity, so whatever causes a note - a
    user's Familize, an info sent to the facade, a member deleted -
    the steward hears it from the facade.  Whoever caused it is recorded only
    as the initiator, so the steward never becomes one of that user's
    conversations.
    """

    from management_common.operation.identity import operation_identity_scope
    from management_common.principal.principal_core import OperationIdentity

    if not options.pop("_family_rendered", False):
        from .tasks import render, TASKS
        from ..resident import record_domain as resident_record_domain
        record = resident_record_domain.find_resident(steward_id)
        trigger = options.pop("task_trigger", None)
        if trigger not in TASKS or TASKS[trigger][1] != "steward":
            raise ValueError("投递给 Steward 必须明确 task_trigger 职责")
        facts = options.pop("task_facts", {"change": content})
        if record and (record.get("family") or {}).get("role") == "steward":
            content = render(record, trigger, facts)
    sender = facade_id or initiated_by
    identity = OperationIdentity.for_actor(sender, initiated_by=initiated_by or sender)
    with operation_identity_scope(identity):
        return resident_domain_port.deliver_resident_message_content(steward_id, sender, content, **options)


def forward_info(facade: Mapping[str, Any], message: Mapping[str, Any], actor: str) -> dict[str, Any] | None:
    """Hand an info message the facade received to the Family's steward (decision_44cf587c1721).

    Whom an info concerns depends on what it says, not on which member the
    next request goes to, so the steward gets it at once and decides which
    members need it.  Like every internal note it comes from the facade; the
    original sender is named in its context.  The facade keeps showing it like
    any Resident shows an info: with the next request.
    """

    steward_id = family_steward_id(facade)
    facade_id = str(facade.get("resident_id") or "")
    info_id = str(message.get("message_id") or "")
    text = "\n".join(
        str(part.get("text") or "")
        for part in message.get("content_parts") or []
        if isinstance(part, Mapping) and part.get("type") == "text" and part.get("text")
    ).strip()
    if not steward_id or not facade_id or not info_id or not text:
        return None
    forward_id = info_forward_message_id(facade_id, info_id)
    try:
        return tell_steward(
            facade_id,
            steward_id,
            actor,
            text,
            message_id=forward_id,
            task_trigger="info_forward",
            task_facts={"info_message_id":info_id,"sender":actor,"content":text},
            runtime_context=(
                f"这是 {actor} 发给 Family 门面 {facade_id} 的 info 消息（背景更新），门面已把它转给你。"
                "按背景转达职责判断哪些成员需要此告知，仅向相关成员定向转告；不广播，不回复原发送者。"
            ),
            business_ref=f"{facade_id}/info/{info_id}",
            channel=(message.get("origin", {}).get("channel") or {}).get("kind", ""),
        )
    except ValueError:
        # Forwarded already, before notes came from the facade: the copy stays as it is.
        if resident_conversation_stream.get_repository().message(steward_id, forward_id):
            return None
        raise


def is_relay_target(facade: Mapping[str, Any], resident_id: str) -> bool:
    """Whether the facade has registered this Resident as a relay target."""
    return bool(resident_id) and resident_id in relay_target_ids(facade)


def relay_delegates(source: tuple[str, str] | None, member_id: str) -> bool:
    """A checked relay authorizes delivery to a member of the same Family (门面委托授权).

    Organization requests and answers to its messages can go to the own steward.
    """

    from ..resident import record_domain as resident_record_domain

    if source is None:
        return False
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not facade:
        return False
    return is_relay_target(facade, member_id)


def families_around(resident_id: str) -> list[dict[str, Any]]:
    with get_lineage_data_store().database.read() as connection:
        return family_storage.families_around(connection, resident_id, max_hops=MAX_RELAY_HOPS)


def identities_of(resident_id: str) -> list[str]:
    """A Resident and the facades of the Families around it, innermost first."""

    return [resident_id, *(family["facade_id"] for family in families_around(resident_id))]


def speaks_for(facade_id: str, member_id: str) -> bool:
    """Whether ``facade_id`` is the facade of a Family that holds ``member_id``."""

    member_id = canonical_actor_id(member_id)
    return bool(facade_id and member_id) and any(
        family["facade_id"] == facade_id for family in families_around(member_id)
    )


def relay_sender(source: tuple[str, str] | None, message: Mapping[str, Any] | None) -> str:
    """The sender whose access a relay's attachments and references are read with; empty if none.

    A message sent to the facade may carry images, files and references like a
    message to any Resident; the facade checks the sender's right to each when
    it arrives.  The member reads them as if the sender had sent the message
    to it directly, but only when the relay carries the facade message
    unchanged: a relay that adds or alters anything is read with the
    relaying actor's own access.  Another Family's message is its member's,
    sent as that Family's facade: it arrived checked with the member's
    access, and is read with it again.
    """

    if source is None or not isinstance(message, Mapping):
        return ""
    stored = resident_conversation_stream.get_repository().message(source[0], source[1])
    if stored is None or message.get("content_parts") != stored.get("content_parts"):
        return ""
    # Each relay records its real initiator, not the original uploader. Recover
    # attachment authority through the existing two-way relay links instead of
    # treating the current router as that uploader. Every copy must still have
    # its exact original author/content and belong to its parent's Family.
    repository = resident_conversation_stream.get_repository()
    current = source
    seen = set()
    while True:
        if current in seen or len(seen) >= MAX_RELAY_HOPS:
            raise PermissionError("Family 附件转交来源循环或超出层级")
        seen.add(current)
        if repository.input_state(*current).get("state") == "cancelled":
            raise PermissionError("Family 附件转交来源已撤回")
        mark = parse_relay_mark(repository.message_business_ref(*current))
        if mark is None:
            break
        parent = relay_source_of(*current)
        if parent != mark or not relay_delegates(parent, current[0]):
            raise PermissionError("Family 附件转交来源关联已失效")
        original = repository.message(*parent)
        if (original is None or original.get("author_id") != stored.get("author_id")
                or original.get("content_parts") != stored.get("content_parts")):
            raise PermissionError("Family 附件转交来源原文已变化或不存在")
        current, stored = parent, original
    author = str(stored.get("author_id") or "")
    origin = stored.get("origin") if isinstance(stored.get("origin"), Mapping) else {}
    initiator = origin.get("initiated_by") if isinstance(origin.get("initiated_by"), Mapping) else {}
    member = str(initiator.get("id") or "") if initiator.get("kind") == "resident" else ""
    if member and member != author:
        if speaks_for(author, member):
            return member
    return author


def complete_relay(source: tuple[str, str], member_id: str, member_message_id: str) -> None:
    """Close the facade message and remember which member message carries it; repeatable."""

    from .. import invariant_locks

    # A nested facade accepts its input in an after-unlock effect. Do not
    # publish a link to that input before the earlier admission effect runs:
    # GetInputState follows the link and must always find the accepted holder.
    invariant_locks.defer_until_state_unlock(lambda: _complete_relay(source, member_id, member_message_id))


def record_relay_link(facade: Mapping[str, Any], message_id: str, member_id: str, member_message_id: str) -> None:
    """Persist the verified link in the caller's admission transaction without publishing Chat."""
    store = get_lineage_data_store()
    with store.family_relays.transaction(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade)) as state:
        links = state.setdefault("links", {})
        links.setdefault(message_id, {
            "resident_id": member_id, "message_id": member_message_id, "relayed_at": utc_now_iso(),
        })
        (state.get("pending_deliveries") or {}).pop(message_id, None)


def _complete_relay(source: tuple[str, str], member_id: str, member_message_id: str) -> None:
    from ..resident import record_domain as resident_record_domain

    facade_id, facade_message_id = source
    facade = resident_record_domain.find_resident(facade_id)
    if not facade:
        return
    repository = resident_conversation_stream.get_repository()
    with resident_record_domain.state_lock(facade_id):
        current = repository.input_state(facade_id, facade_message_id).get("state")
        if current == "queued":
            record_relay_link(facade, facade_message_id, member_id, member_message_id)
            show_request(facade_id, facade_message_id)
            repository.set_input_state(facade_id, facade_message_id, "completed")
    if current == "queued" and facade_configuration(facade):
        from . import recovery as family_recovery
        family_recovery.relay_completed(facade, facade_message_id)
    if current == "cancelled":
        # A withdrawal wins admission; cancel the accepted copy outside the review transaction.
        from ..resident import protocol as resident_protocol
        message = repository.message(facade_id, facade_message_id)
        resident_protocol.cancel_resident_input(member_id, str(message["author_id"]), member_message_id)


# The latest notices a facade kept; the steward's facade summary reads them.
KEPT_NOTICE_LIMIT = 20


def keep_notice(facade_id: str, message_id: str, actor: str, reason: str = "") -> dict[str, Any]:
    """Keep a facade message that asks nobody to act: a result report or a plain notice.

    The Router judges that the sender only tells the Family something, such
    as a delivery with its own reply path, so no member gets it: the facade
    closes it like a relayed request, without any member's input, quota
    review or turn.  The facade Conversation shows it and the latest
    notices are a source of the facade summary, so members find it there
    when they need it. An unrouted failure can be kept without reopening
    the input or replacing its failure receipt. Keeping it again is safe.
    """

    from . import recovery as family_recovery; from ..resident import record_domain as resident_record_domain

    facade = resident_record_domain.find_resident(facade_id)
    if not is_facade(facade):
        raise ValueError("目标必须是门面")
    validate_relay(relay_mark(facade_id, message_id), actor)
    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if not message:
        raise KeyError("门面消息不存在")
    store = get_lineage_data_store()
    lineage_id = resident_lineage.lineage_id(facade)
    with resident_record_domain.state_lock(facade_id):
        current = repository.input_state(facade_id, message_id).get("state")
        if current == "cancelled":
            return {"status": "withdrawn", "message_id": message_id}
        if message_id in relay_links(facade):
            raise ValueError("该门面请求已经转交成员")
        with store.family_relays.transaction(lineage_id, facade_id) as state:
            notices = state.setdefault("notices", {})
            if current not in {"queued", "failed"} and message_id not in notices:
                raise ValueError("门面请求已结束或正在执行，不能作为告知收下")
            if message_id not in notices:
                notices[message_id] = {"author_id": str(message.get("author_id") or ""),
                                       "kept_at": utc_now_iso(), "reason": str(reason or "").strip()[:300]}
                for stale in sorted(notices, key=lambda key: str(notices[key].get("kept_at") or ""))[:-KEPT_NOTICE_LIMIT]:
                    notices.pop(stale)
        if current in {"queued", "failed"}:
            show_request(facade_id, message_id)
        if current == "queued":
            repository.set_input_state(facade_id, message_id, "completed")
    if current == "queued" and facade_configuration(facade):
        family_recovery.relay_completed(facade, message_id)
    return {"status": "kept", "message_id": message_id}


def kept_notice(facade: Mapping[str, Any], message_id: str) -> bool:
    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade))
    return message_id in (state.get("notices") or {})


def kept_notices(facade: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The notices the facade kept, oldest first, each with its text."""

    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade))
    facade_id = resident_lineage.resident_id(facade)
    repository = resident_conversation_stream.get_repository()
    kept = []
    for message_id, entry in sorted((state.get("notices") or {}).items(), key=lambda item: str(item[1].get("kept_at") or "")):
        message = repository.message(facade_id, message_id) or {}
        text = "\n".join(str(part.get("text") or "") for part in message.get("content_parts") or []
                         if isinstance(part, Mapping) and part.get("type") == "text").strip()
        kept.append({"message_id": message_id, **dict(entry), "text": text})
    return kept


def show_request(facade_id: str, message_id: str) -> None:
    """Put a facade request in the facade Conversation; repeatable.

    A request shows when it arrives, while the Router still chooses a member;
    a request accepted before this rule shows when it is relayed.
    """

    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if message is not None:
        from ..resident import record_domain as resident_record_domain
        routing_snapshot(resident_record_domain.find_resident(facade_id), message)
    if message is None or message.get("activated_at"):
        return
    # The public message leaves out business_ref; a nested facade's message
    # carries the outer relay mark, and the stored message must not change.
    business_ref = repository.message_business_ref(facade_id, message_id)
    if business_ref:
        message = {**message, "business_ref": business_ref}
    repository.commit_user_message(facade_id, message, activated_at=utc_now_iso())


def relayed_outcomes(request_ids: Mapping[str, list[str]]) -> dict[str, dict[str, Any]]:
    """The latest outcome of each facade's requests, as its members finished them.

    ``request_ids`` maps Residents to the requests one sender made there; only
    facades with relays are answered.  A facade never runs a turn, so a request
    is answered when the member that took it finishes: the result is that
    member's input state under the facade request's ID, or ``{}`` while none
    has finished (decision_44cf587c1721).  The newest relays are checked.
    """

    records = get_lineage_data_store().family_relays.by_keys(list(request_ids))
    repository = resident_conversation_stream.get_repository()
    # Many requests pass the same facades and members: read each Resident once.
    relays = _RelayBatch({})
    outcomes: dict[str, dict[str, Any]] = {}
    for facade_id, state in records.items():
        links = state.get("links") if isinstance(state.get("links"), Mapping) else {}
        carried: dict[tuple[str, str], str] = {}
        by_member: dict[str, list[str]] = {}
        for request_id in list(request_ids.get(facade_id) or [])[-MAX_ACTIVITY_LINKS:]:
            link = links.get(str(request_id))
            if not isinstance(link, Mapping):
                continue
            # A nested Family's request is answered by the member that does the work.
            _, (member_id, member_message_id) = relays.holder(
                str(link.get("resident_id") or ""), str(link.get("message_id") or ""),
            )
            if member_id and member_message_id:
                carried[(member_id, member_message_id)] = str(request_id)
                by_member.setdefault(member_id, []).append(member_message_id)
        latest: dict[str, Any] = {}
        if by_member:
            for member_id, member_state in repository.latest_notifiable_input_states_for_messages(by_member).items():
                request_id = carried.get((member_id, str(member_state.get("message_id") or "")))
                if request_id and (str(member_state.get("updated_at") or ""), request_id) > (
                    str(latest.get("updated_at") or ""), str(latest.get("message_id") or ""),
                ):
                    latest = {**member_state, "message_id": request_id}
        outcomes[facade_id] = latest
    return outcomes


def relay_source_of(member_id: str, member_message_id: str) -> tuple[str, str] | None:
    """The facade message a member message carries, when the facade recorded that relay."""

    from ..resident import record_domain as resident_record_domain

    source = parse_relay_mark(
        resident_conversation_stream.get_repository().message_business_ref(member_id, member_message_id)
    )
    if source is None:
        return None
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not is_facade(facade):
        return None
    link = relay_links(facade).get(source[1]) or {}
    if link.get("resident_id") != member_id or link.get("message_id") != member_message_id:
        return None
    return source


MAX_ACTIVITY_LINKS = 20
# A message passes at most this many facades; the Family Router refuses deeper relays.
MAX_RELAY_HOPS = 4


def relay_sources_of(member_id: str, member_message_id: str) -> list[tuple[str, str]]:
    """Every facade message a member message carries, innermost first.

    In a nested Family the inner facade's message was itself relayed from the
    outer facade, so the member's work answers both.
    """

    sources: list[tuple[str, str]] = []
    current = (member_id, member_message_id)
    while len(sources) < MAX_RELAY_HOPS:
        source = relay_source_of(*current)
        if source is None or source in sources:
            break
        sources.append(source)
        current = source
    return sources


def relay_holder(resident_id: str, message_id: str) -> tuple[list[str], tuple[str, str]]:
    """Follow relays down from a message: the facades it passed and the Resident message that does the work.

    Until an inner facade's Router relays it, the inner facade holds it.
    """

    return _RelayBatch({}).holder(resident_id, message_id)


class _RelayBatch:
    """Relay graph facts for one projection; each Resident is read once."""

    def __init__(self, links: Mapping[str, Mapping[str, Any]]) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.links: dict[str, dict[str, Any]] = {}
        self.holders = {
            message_id: self.holder(str(link.get("resident_id") or ""), str(link.get("message_id") or ""))
            for message_id, link in links.items()
        }

    def record(self, resident_id: str) -> dict[str, Any]:
        from ..resident import record_domain as resident_record_domain
        if resident_id not in self.records:
            self.records[resident_id] = resident_record_domain.find_resident_for_admission(resident_id) or {}
        return self.records[resident_id]

    def member_view(self, resident_id: str) -> dict[str, str]:
        return {"title": str(self.record(resident_id).get("title") or "")}

    def holder(self, resident_id: str, message_id: str) -> tuple[list[str], tuple[str, str]]:
        via: list[str] = []
        current = (resident_id, message_id)
        while len(via) < MAX_RELAY_HOPS:
            record = self.record(current[0])
            if not is_facade(record):
                break
            if current[0] not in self.links:
                self.links[current[0]] = relay_links(record)
            link = self.links[current[0]].get(current[1]) or {}
            if not link.get("resident_id") or not link.get("message_id") or current[0] in via:
                break
            via.append(current[0])
            current = (str(link["resident_id"]), str(link["message_id"]))
        return via, current


def relay_activity(facade_id: str) -> dict[str, Any] | None:
    """The facade's work as seen by ``resident.work_started``: a member running one of its relayed messages.

    ``None`` when the Resident is not a facade.  Only the most recent relays
    are checked; an older relay still running is reported once a newer one
    finishes or when it is among the latest.
    """

    from ..resident import record_domain as resident_record_domain

    facade = resident_record_domain.find_resident(facade_id)
    if not is_facade(facade):
        return None
    links = sorted(
        relay_links(facade).items(), key=lambda item: str(item[1].get("relayed_at") or ""), reverse=True,
    )[:MAX_ACTIVITY_LINKS]
    repository = resident_conversation_stream.get_repository()
    batch = _RelayBatch(dict(links))
    states = resident_mailbox.InputProjection(
        [holder for _, holder in batch.holders.values()], repository).states()
    for facade_message_id, (_, holder) in batch.holders.items():
        member_id, member_message_id = holder
        state = states.get(holder, {})
        if str(state.get("state") or "") == "running":
            return {
                "active": True,
                "message_id": facade_message_id,
                "started_at": str(state.get("updated_at") or ""),
                "status": "running",
                "member_resident_id": member_id,
            }
    return {"active": False}


def withdraw_request(facade: Mapping[str, Any], message_id: str, actor: str, *, manager: bool) -> None:
    """Withdraw a facade request no member has yet: being routed, waiting for members or for its quota review.

    Its sender or a facade owner withdraws it; the Router's later choice then
    relays nothing (family_quota.relay_message reports it withdrawn).
    """

    from ..resident import record_domain as resident_record_domain

    facade_id = resident_lineage.resident_id(facade)
    repository = resident_conversation_stream.get_repository()
    with resident_record_domain.state_lock(facade_id):
        message = repository.message(facade_id, message_id)
        if not message or message.get("role") != "user":
            raise KeyError("queue item not found")
        if message_id in relay_links(facade):
            raise ValueError("这条请求已经交给成员，请刷新后在成员处撤回或停止")
        if str(repository.input_state(facade_id, message_id).get("state") or "") != "queued":
            raise ValueError("这条请求已经结束，不能再撤回")
        if not (manager or same_actor(message.get("author_id"), actor)):
            raise PermissionError("只有能管理门面的身份或这条请求的发送者可以撤回")
        repository.set_input_state(facade_id, message_id, "cancelled", updated_at=utc_now_iso())


def relay_links(facade: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade))
    return {
        str(key): dict(value)
        for key, value in (state.get("links") or {}).items()
        if isinstance(value, Mapping)
    }


def project_input_state(
    facade: Mapping[str, Any], message_id: str, state: dict[str, Any], *,
    include_progress: bool = False, include_context: bool = False,
) -> dict[str, Any]:
    """The external request follows its worker, not the facade's routing receipt.

    Keep the facade request identity and the worker's canonical reply IDs;
    GetMessage already resolves those replies through the facade projection.
    """
    from ..resident import protocol as resident_protocol

    facade_id = resident_lineage.resident_id(facade)
    _, holder = relay_holder(facade_id, message_id)
    if holder != (facade_id, message_id):
        projected = resident_protocol._stored_resident_input_state(
            *holder, include_progress=include_progress, include_context=include_context,
        )
        return {**projected, "message_id": message_id}
    if include_context:
        # A facade has no Provider context before handing the request on.
        state = {**state, "in_context": False}
    if include_progress and state.get("state") == "queued":
        request = resident_conversation_stream.get_repository().message(facade_id, message_id)
        if request:
            shown = project_messages(facade, [request], input_states={message_id: "queued"})
            if shown[0].get("relay"):
                state = {**state, "progress": shown[0]["relay"]}
    return state


def project_snapshot(facade: Mapping[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Show the facade Conversation like any Resident's: each request followed by the Family's reply.

    Each request carries its own progress (routing, its place in the member's
    queue, the member's live work), so several requests in flight each show
    theirs. Family-wide display activity is separate from that request state.
    """

    from . import activity as family_activity

    facade_id = resident_lineage.resident_id(facade)
    snapshot = family_activity.project_states({facade_id: snapshot})[facade_id]
    states = {
        str(item.get("message_id") or ""): str(item.get("state") or "")
        for item in snapshot.get("input_states") or []
        if isinstance(item, Mapping)
    }
    snapshot["messages"] = project_messages(facade, list(snapshot.get("messages") or []), input_states=states)
    # The facade's completed routing receipt is not the worker's outcome.
    # Reuse the already batched relay projection, without a per-message RPC.
    work = {str(message.get("message_id") or ""): message["relay"]["work"]
            for message in snapshot["messages"] if isinstance(message, Mapping)
            and isinstance(message.get("relay"), Mapping) and "work" in message["relay"]}
    snapshot["input_states"] = [
        {**item, "work": copy.deepcopy(work[item["message_id"]])}
        if item.get("message_id") in work else item
        for item in snapshot.get("input_states") or []
    ]
    snapshot.update(_project_runtime(facade, snapshot, states))
    snapshot["family_facade"] = {**facade_configuration(facade), **chat_presentation(facade)}
    return snapshot


# A facade request the Router has not relayed yet.
ROUTING_STATE = "routing"
INFO_MARKS = ("held_info", "released_with", "held_info_steward")


def _pending_review_views(facade, review_candidates, held, repository):
    from ..resident import message_contract as resident_message_contract; from ..graph import paths as trigger_paths

    facade_id = resident_lineage.resident_id(facade)
    family_id = facade_configuration(facade).get("family_id")
    views = trigger_paths.family_review_progress(
        resident_lineage.lineage_id(facade), family_id, facade_id, review_candidates,
    ) if review_candidates and family_id else {}
    reviews, scopes = held.get("requests") or {}, held.get("scope_requests") or {}
    notices = {}
    for mid in review_candidates:
        if (scopes.get(mid) or {}).get("status") == "waiting":
            views[mid] = {"state": "scope_review"}
        elif (review := reviews.get(mid) or {}).get("status") == "waiting":
            views[mid] = {"state": "quota_review", "resident_id": review["member_id"],
                          "quota_remaining_percent": review.get("quota_remaining_percent"),
                          "steward_message_id": resident_message_contract.derived_message_identity(
                              "family-quota-review", facade_id, mid)}
        if view := views.get(mid):
            notice = view.pop("steward_message_id", None)
            if notice and view["state"] == "quota_review":
                notices[mid] = notice
    steward = family_steward_id(facade) if notices else ""
    if steward:
        observed = repository.input_statuses_by_id([(steward, notice) for notice in notices.values()])
        for mid, notice in notices.items():
            views[mid]["review_task_state"] = observed.get((steward, notice), {}).get("state", "")
    return views


def project_messages(
    facade: Mapping[str, Any], messages: list[Any], *, input_states: Mapping[str, str] | None = None,
) -> list[Any]:
    """Each request keeps its sender and carries its relay; its member replies follow it as the facade's replies.

    Replies, intermediate outputs included, are read from the member
    Conversation on every projection, never copied.  With ``input_states``
    (a live snapshot) unfinished requests carry their progress, and a request
    still waiting for the Router carries ``relay.state == "routing"``.
    """

    facade_id = resident_lineage.resident_id(facade)
    links = relay_links(facade)
    held = get_lineage_data_store().family_quota_reviews.by_keys([facade_id]).get(facade_id, {})
    from . import recovery as family_recovery
    recoveries = family_recovery.records(facade)
    repository = resident_conversation_stream.get_repository()
    states = dict(input_states or {})
    unlinked = [(facade_id, str(message["message_id"])) for message in messages
                if isinstance(message, dict) and message.get("role") == "user" and message.get("message_id")
                and message["message_id"] not in links
                and (message["message_id"] not in states or states[message["message_id"]] == "failed")
                and not any(message.get(mark) for mark in INFO_MARKS)]
    state_details = repository.input_states_by_id(unlinked) if unlinked else {}
    if unlinked:
        states.update({message_id: value.get("state", "")
                       for (_, message_id), value in state_details.items()})
    members: dict[str, dict[str, Any]] | None = {} if input_states is not None else None
    member_ids = family_members(facade) if input_states is not None else []
    selected = {str(message.get("message_id") or ""): links[str(message["message_id"])]
                for message in messages if isinstance(message, dict) and message.get("role") == "user"
                and str(message.get("message_id") or "") in links}
    review_candidates = [m["message_id"] for m in messages if isinstance(m, dict) and m.get("role") == "user"
                         and states.get(m.get("message_id")) == "queued" and m["message_id"] not in links
                         and m["message_id"] not in recoveries and not any(m.get(mark) for mark in INFO_MARKS)]
    review_views = _pending_review_views(facade, review_candidates, held, repository)
    projected = _relay_views(selected, repository, members)
    result: list[Any] = []
    shared_replies: dict[tuple[str, str], dict[str, Any]] = {}
    for message in messages:
        result.append(message)
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        message_id = str(message.get("message_id") or "")
        if (message_id not in links and states.get(message_id) == "cancelled"
                and not any(message.get(mark) for mark in INFO_MARKS)):
            result[-1] = _withdrawn_request(message)
            continue
        if message_id in recoveries:
            message["relay"] = family_recovery.view(facade, recoveries[message_id])
            continue
        link = links.get(message_id)
        if not link:
            if states.get(message_id) == "failed" and not any(message.get(mark) for mark in INFO_MARKS):
                message["relay"] = {"state": "failed", "error":
                    state_details.get((facade_id, message_id), {}).get("error") or {}}
                continue
            if (input_states or {}).get(message_id) == "queued" and not any(message.get(mark) for mark in INFO_MARKS):
                if message_id in review_views:
                    message["relay"] = review_views[message_id]
                elif _unavailable_handoff(facade, message):
                    message["relay"] = {"state": "failed", "error": {"message": "原卡片的发出成员已不可用，未重新路由"}}
                elif direct := direct_member(facade, message):
                    # Match dispatch's frozen author policy, including Solo and
                    # question ownership, rather than announcing Router work.
                    message["relay"] = {"state": "delivering", "resident_id": direct, **_member_view(direct)}
                else:
                    message["relay"] = {"state": ROUTING_STATE}
            continue
        relay, reply_messages = projected[message_id]
        message["relay"] = relay
        if relay.get("withdrawn"):
            result[-1] = _withdrawn_request(message)
            continue
        channel = (message.get('origin') or {}).get('channel') if resident_domain_port.is_personal_mobile_message(facade, message) else None
        if channel:
            relay['request_channel'] = channel
        for reply in reply_messages:
            # Several original requests can share one Mailbox execution. The
            # reply remains one message, with all visible request associations.
            key = (str(relay.get("resident_id") or ""), str(reply.get("message_id") or ""))
            existing = shared_replies.get(key) if key[1] else None
            if existing is not None:
                requests = (existing.get("family_context") or existing["family_reply"])["request_message_ids"]
                if message_id not in requests:
                    requests.append(message_id)
                if channel:
                    (existing.get('family_context') or existing['family_reply'])['request_channel'] = channel
                continue
            shown = _facade_reply(facade_id, reply, relay, message_id, channel=channel)
            result.append(shown)
            if key[1]:
                shared_replies[key] = shown
    for message in result:
        if message.get('relay') and resident_domain_port.is_personal_mobile_message(facade, message):
            message['relay']['request_channel'] = message['origin']['channel']
    return _with_member_positions(result, repository)


def _with_member_positions(messages: list[Any], repository: Any) -> list[Any]:
    """Carry durable output order without scattering request blocks."""
    selected = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("withdrawn"):
            continue
        source = message.get("family_reply") or message.get("family_context") or message.get("relay") or {}
        resident_id = str(source.get("resident_id") or "")
        message_id = str(source.get("grouped_into_message_id") or source.get("message_id") or "")
        if resident_id and message_id:
            selected.append((index, resident_id, message_id))
    positions = repository.message_positions([(resident, identity) for _, resident, identity in selected]) if selected else {}
    for index, resident, identity in selected:
        position = positions.get((resident, identity))
        if position is not None:
            messages[index] = {**messages[index], "family_position": {"resident_id": resident, "ordinal": position}}
    return messages


def _withdrawn_request(message: Mapping[str, Any]) -> dict[str, Any]:
    """Keep a facade's place in history without displaying the withdrawn body."""
    projected = {key: value for key, value in message.items()
                 if key not in {"content", "quote", "context_refs", "attachments", "input_media"}}
    return {**projected, "content_parts": [], "withdrawn": True}


def relayed_rounds(facade: Mapping[str, Any], message_ids: list[str]) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    """For each relayed request: the member that took it and that member's replies.

    Requests not relayed yet are left out.
    """

    links = relay_links(facade)
    repository = resident_conversation_stream.get_repository()
    return _relay_views({message_id: links[message_id] for message_id in message_ids if message_id in links}, repository)


# The facade's own work phases: the Router is choosing a member, or the member
# has the message but has not started it.
ROUTING_PHASE = "family_routing"
WAITING_PHASE = "family_waiting"


def _project_runtime(
    facade: Mapping[str, Any], snapshot: Mapping[str, Any], input_states: Mapping[str, str],
) -> dict[str, Any]:
    """The facade's work state: a member running one of its requests, waiting for one, or the Router routing.

    The live activity belongs to each request (``relay.activities``), so the
    facade itself shows none.
    """

    base = dict(snapshot.get("state") or {})
    repository = resident_conversation_stream.get_repository()
    links = relay_links(facade)
    waiting: tuple[str, str, str] | None = None
    recent = dict(sorted(links.items(), key=lambda item: str(item[1].get("relayed_at") or ""), reverse=True)[:MAX_ACTIVITY_LINKS])
    batch = _RelayBatch(recent)
    states = resident_mailbox.InputProjection(
        [holder for _, holder in batch.holders.values()], repository).states()
    member_states: dict[str, dict[str, Any]] = {}
    for facade_message_id in recent:
        _, (member_id, member_message_id) = batch.holders[facade_message_id]
        if (member_id, member_message_id) not in states:
            continue
        input_state = states[(member_id, member_message_id)]
        state = str(input_state.get("state") or "")
        progress_id = str(input_state.get("grouped_into_message_id") or member_message_id)
        if state not in {"queued", "running"}:
            continue
        try:
            if member_id not in member_states:
                member_states[member_id] = repository.current_state(member_id)
            member_state = member_states[member_id]
        except KeyError:
            continue
        if state == "running" and member_state.get("active_message_id") == progress_id:
            return {
                "state": {
                    **base,
                    "work_state": str(member_state.get("work_state") or "running"),
                    "work_phase": str(member_state.get("work_phase") or ""),
                    "active_message_id": facade_message_id,
                    "family_member": {"resident_id": member_id, **_member_view(member_id)},
                },
                "activities": [],
            }
        if state == "queued" and waiting is None:
            waiting = (facade_message_id, member_id, member_message_id)
    if waiting is not None:
        facade_message_id, member_id, _ = waiting
        return {"state": {
            **base, "work_state": "queued", "work_phase": WAITING_PHASE, "active_message_id": facade_message_id,
            "family_member": {"resident_id": member_id, **_member_view(member_id)},
        }, "activities": []}
    unrelayed = [message_id for message_id, state in input_states.items() if state == "queued" and message_id not in links]
    if not unrelayed:
        return {}
    relays = {str(message.get("message_id") or ""): message.get("relay") or {}
              for message in snapshot.get("messages") or [] if isinstance(message, Mapping)}
    delivering = [relays[message_id] for message_id in unrelayed if (relays.get(message_id) or {}).get("state") == "delivering"]
    if len(delivering) < len(unrelayed):
        return {"state": {**base, "work_state": "queued", "work_phase": ROUTING_PHASE, "active_message_id": ""},
                "activities": []}
    # A quote can identify its recipient without the Router.
    member = delivering[0]
    return {"state": {
        **base, "work_state": "queued", "work_phase": WAITING_PHASE, "active_message_id": unrelayed[0],
        "family_member": {"resident_id": member["resident_id"], "title": str(member.get("title") or "")},
    }, "activities": []}


def projected_reply(facade: Mapping[str, Any], message_id: str) -> dict[str, Any] | None:
    """A member message shown in the facade Conversation, as shown there, looked up by its message ID."""

    from .. import personal_history
    historical = personal_history.message(facade, message_id)
    if historical is not None:
        return historical
    found = relayed_reply(facade, message_id)
    if found is None:
        return None
    worker_id = found["worker_id"]
    relay = {"resident_id": worker_id, "title": _member_view(worker_id).get("title", ""),
             "via": [{"resident_id": item, **_member_view(item)} for item in found["via"]]}
    source = resident_conversation_stream.get_repository().message(facade['resident_id'], found['request_message_id']) or {}
    channel = source.get('origin', {}).get('channel') if resident_domain_port.is_personal_mobile_message(facade, source) else None
    return _facade_reply(resident_lineage.resident_id(facade), found["reply"], relay, found["request_message_id"], channel=channel)


def _reply_input(reply):
    reply = reply or {}
    return str((reply.get("conversation_context") or {}).get("request_message_id")
               or reply.get("display_reply_to_message_id") or reply.get("reply_to_message_id") or "")


def _direct_answer(owner, answer, question, request):
    """A direct continuation belongs to the same sender and the exact question's answer slot."""
    card = question_set(question)
    return bool(card and answer and request and request.get("role") == "user"
                and answer.get("role") == "user" and not answer.get("business_ref")
                and answer.get("author_id") and answer["author_id"] == request.get("author_id")
                and answer.get("message_id") == card.get("answer_message_id") == question_answer_id(owner, question["message_id"])
                and answered_set(answer) == question["message_id"])


def _include_question_replies(rounds, repository):
    # A direct answer has its own display block on the worker. Only its
    # verified question edge can extend a projected request into that block.
    pending = [(key, reply) for key, value in rounds.items() for reply in value["replies"]
               if question_set(reply)]
    visited = set()
    while pending:
        candidates = []
        for key, question in pending:
            slot = (key[0], question_set(question)["answer_message_id"])
            if (key, slot) not in visited:
                visited.add((key, slot))
                candidates.append((key, question, slot, (key[0], _reply_input(question))))
        if not candidates:
            break
        stored = repository.messages.stored_messages_many(
            list(dict.fromkeys(identity for _, _, slot, parent in candidates for identity in (slot, parent))))
        verified = [(key, slot) for key, question, slot, parent in candidates
                    if _direct_answer(key[0], stored.get(slot), question, stored.get(parent))]
        blocks = repository.reply_blocks(list(dict.fromkeys(slot for _, slot in verified)),
                                         limit=MAX_PROJECTED_REPLIES) if verified else {}
        pending = []
        for key, slot in verified:
            replies = rounds[key]["replies"]
            seen = {reply["message_id"] for reply in replies}
            for reply in blocks[slot]["replies"]:
                if reply["message_id"] not in seen:
                    replies.append(reply)
                    seen.add(reply["message_id"])
                    if question_set(reply):
                        pending.append((key, reply))
            # The existing facade page keeps the latest replies in trace order.
            if len(replies) > MAX_PROJECTED_REPLIES:
                replies.sort(key=lambda item: (item.get("conversation_position") or {}).get("ordinal", 0))
                del replies[:-MAX_PROJECTED_REPLIES]


class _ReplyLookup:
    """One read's selected reply messages and current relay facts, never a global cache."""

    def __init__(self, repository, identities):
        self.repository = repository
        self.owners = repository.agent_data.chat.message_agent_ids_many(identities)
        self.messages = {}
        self.groups = {}
        self.sources = {}
        self.edges = {}
        self.carried = {}
        self.graph = _RelayBatch({})
        by_owner = {}
        for identity, owners in self.owners.items():
            for owner in owners:
                by_owner.setdefault(owner, []).append(identity)
        self.load_many([(owner, identity) for owner, messages in by_owner.items() for identity in messages])
        # The replies often belong to the same input. Read those inputs once.
        self.load_many([(owner, parent) for owner, identities in by_owner.items() for identity in identities
                        if (parent := _reply_input(self.message(owner, identity)))])
        parents = [(owner, self.request_for(owner, self.message(owner, identity)))
                   for owner, messages in by_owner.items() for identity in messages]
        parent_keys = [(owner, identity) for owner, identity in parents if identity]
        self.load_many(parent_keys)
        self.groups.update(resident_mailbox.members_of_many(parent_keys, stored_messages=self.messages))
        self.inputs = {}
        for owner, parent in self.groups:
            self.inputs.setdefault(owner, set()).update((parent, *self.groups[owner, parent]))
        self.load_edges({source for message in self.messages.values() if message
                         if (source := parse_relay_mark(message.get('business_ref', ''))) is not None})

    def load_edges(self, sources):
        from management_common.location_records import located_record
        missing = [source for source in sources if source not in self.edges]
        with membership_projection(owner for owner, _ in missing):
            wanted = [(resident_lineage.lineage_id(record), owner, identity)
                      for owner, identity in missing
                      if is_facade(record := self.graph.record(owner))]
        self.edges.update({source: {} for source in missing})
        if not wanted:
            return
        with get_lineage_data_store().database.read() as connection:
            rows = connection.execute(
                "SELECT requested.resident_id,requested.message_id,"
                "relay.relay_json #> ARRAY['links',requested.message_id] AS link "
                "FROM unnest(%s::text[],%s::text[],%s::text[]) "
                "requested(lineage_id,resident_id,message_id) "
                "JOIN family_relays relay USING(lineage_id,resident_id)",
                tuple(list(column) for column in zip(*wanted)),
            ).fetchall()
        for row in rows:
            link = located_record(row['link']) if row['link'] is not None else {}
            if isinstance(link, Mapping):
                self.edges[(row['resident_id'], row['message_id'])] = link

    def load(self, owner, identities):
        self.load_many([(owner, identity) for identity in identities])

    def load_many(self, requests):
        missing = list(dict.fromkeys(key for key in requests if key not in self.messages))
        if missing:
            found = self.repository.messages.stored_messages_many(missing)
            self.messages.update({key: found.get(key) for key in missing})

    def message(self, owner, identity):
        from ..resident.conversation_records import message_from_storage
        self.load(owner, [identity])
        stored = self.messages[(owner, identity)]
        return message_from_storage(stored) if stored is not None else None

    def request_for(self, owner, reply):
        identity = _reply_input(reply)
        seen = set()
        while identity and identity not in seen:
            seen.add(identity)
            answer = self.message(owner, identity)
            source = answered_set(answer)
            if not source or (self.messages.get((owner, identity)) or {}).get("business_ref"):
                break
            question = self.message(owner, source)
            parent = _reply_input(question)
            if not parent or not _direct_answer(owner, answer, question, self.message(owner, parent)):
                break
            identity = parent
        return identity

    def members(self, owner, identity):
        key = (owner, identity)
        if key not in self.groups:
            self.groups[key] = resident_mailbox.members_of({'resident_id': owner}, identity)
        return self.groups[key]

    def source(self, owner, identity):
        key = (owner, identity)
        if key not in self.sources:
            self.load(owner, [identity])
            source = parse_relay_mark((self.messages[key] or {}).get('business_ref', ''))
            valid = None
            if source is not None and is_facade(self.graph.record(source[0])):
                self.load_edges([source])
                link = self.edges[source]
                if (link.get('resident_id'), link.get('message_id')) == key:
                    valid = source
            self.sources[key] = valid
        return self.sources[key]

    def legacy_carried(self, facade):
        """Legacy edges only for the selected replies' actual inputs.

        Missing relay marks still require the accepted ledger, but unrelated
        workers and inputs cannot own these selected messages. Keep ledger
        order for ambiguous historical identities and shared groups.
        """
        facade_id = resident_lineage.resident_id(facade)
        if facade_id in self.carried:
            return self.carried[facade_id]
        inputs = self.inputs
        carried = {}
        if inputs:
            links = relay_links(facade)
            from ..resident import catalog as resident_catalog
            member_ids = {str(link.get('resident_id') or '') for link in links.values()}
            missing = member_ids - self.graph.records.keys()
            missing.discard('')
            if missing:
                records = {item['resident_id']: item for item in
                           resident_catalog.get_catalog().get_identity_records(missing)}
                self.graph.records.update({rid: records.get(rid, {}) for rid in missing})
            with membership_projection(member_ids):
                for request_id, link in links.items():
                    member_id = str(link.get('resident_id') or '')
                    message_id = str(link.get('message_id') or '')
                    if not is_facade(self.graph.record(member_id)) and message_id not in inputs.get(member_id, ()):
                        continue
                    via, (worker_id, worker_message_id) = self.graph.holder(member_id, message_id)
                    if worker_message_id in inputs.get(worker_id, ()):
                        carried.setdefault(worker_id, {})[worker_message_id] = (request_id, member_id, via)
        self.carried[facade_id] = carried
        return carried


def relayed_replies(facade: Mapping[str, Any], message_ids) -> dict[str, dict[str, Any]]:
    """Selected replies, validating every relay edge with shared request-local facts."""
    facade_id = resident_lineage.resident_id(facade)
    return {identity: reply for (_, identity), reply in
            relayed_replies_many({facade_id: facade}, {facade_id: message_ids}).items()}


def relayed_replies_many(facades, requests):
    """Validate selected replies across facades using one request-local lookup."""
    wanted = {place: list(dict.fromkeys(str(identity or '').strip() for identity in identities
                                       if str(identity or '').strip())) for place, identities in requests.items()
              if facades.get(place) is not None}
    with membership_projection(wanted):
        lookup = _ReplyLookup(resident_conversation_stream.get_repository(),
                              list(dict.fromkeys(identity for identities in wanted.values() for identity in identities)))
        return {(place, identity): found for place, identities in wanted.items() for identity in identities
                if (found := _relayed_reply(facades[place], identity, lookup)) is not None}


def relayed_reply(facade: Mapping[str, Any], message_id: str) -> dict[str, Any] | None:
    return relayed_replies(facade, [message_id]).get(str(message_id or '').strip())


def _relayed_reply(facade: Mapping[str, Any], message_id: str, lookup) -> dict[str, Any] | None:
    """A member message shown in the facade Conversation: the request it answers, who took it, and the message.

    Every Agent message a member writes answering a relayed request shows,
    intermediate outputs included.  ``member_id`` is the Family's member that
    took the request; ``worker_id`` the Resident that wrote the message, which
    differs in a nested Family, reached ``via`` its facades.
    """

    clean = str(message_id or "")
    if not clean:
        return None
    repository = resident_conversation_stream.get_repository()
    found = _reply_by_source(facade, clean, repository, lookup)
    if found is not None:
        return found
    # Historical inputs can lack relay marks. Preserve their projection,
    # sharing graph facts across requests rather than hydrating every path.
    carried = lookup.legacy_carried(facade)
    # A message lives in one Conversation: each Resident doing the Family's work is read once.
    for worker_id, requests in carried.items():
        reply = lookup.message(worker_id, clean)
        if reply is None or (reply.get("role") != "agent" and not reply.get("conversation_context")):
            continue
        reply_to = lookup.request_for(worker_id, reply)
        found = requests.get(reply_to)
        if found is None:
            members = lookup.members(worker_id, reply_to)
            candidates = [(worker_id, item) for item in requests if item in members]
            sources = resident_mailbox.InputProjection(candidates, repository).reply_sources()
            found = next((requests[key[1]] for key, source in sources.items() if source[1] == reply_to), None)
        if found is None:
            continue
        request_id, member_id, via = found
        return {"request_message_id": request_id, "member_id": member_id, "worker_id": worker_id,
                "via": via, "reply": reply}
    return None


def _reply_by_source(facade, message_id, repository, lookup):
    """Invert one reply's durable relay chain, without visiting other requests.

    An identity lookup only finds candidates. Every edge must be both the
    input's stored mark and the facade's current accepted relay. Reassignment
    therefore cannot make an old worker's output belong to the new worker.
    """
    facade_id = resident_lineage.resident_id(facade)
    matches = []
    owners = lookup.owners.get(message_id, [])
    if len(owners) != 1:
        # Repeated identities across Chats retain the ledger's original
        # ordering; a global candidate lookup must not choose their owner.
        return None
    for worker_id in owners:
        reply = lookup.message(worker_id, message_id)
        if not reply or (reply.get("role") != "agent" and not reply.get("conversation_context")):
            continue
        reply_to = lookup.request_for(worker_id, reply)
        if not reply_to:
            continue
        members = lookup.members(worker_id, reply_to)
        if members:
            # Mixed legacy/current marks in a shared group cannot establish
            # the ledger's chosen request from just one reverse chain.
            return None
        current = (worker_id, reply_to)
        via = []
        seen = {current}
        for _ in range(MAX_RELAY_HOPS):
            source = lookup.source(*current)
            if source is None or source in seen:
                break
            seen.add(source)
            if source[0] == facade_id:
                matches.append({"request_message_id": source[1], "member_id": current[0],
                                "worker_id": worker_id, "via": list(reversed(via)), "reply": reply})
                break
            via.append(source[0])
            current = source
    return matches[0] if len(matches) == 1 else None


def projection_targets(event: Mapping[str, Any]) -> list[str]:
    """The facades whose projected Conversation changes with this member Conversation event."""

    resident_id = str(event.get("resident_id") or "")
    if not resident_id:
        return []
    from . import activity as family_activity

    message_ids = event_input_ids(event)
    expanded = list(dict.fromkeys([
        *message_ids,
        *(member for message_id in message_ids
          for member in resident_mailbox.members_of({"resident_id": resident_id}, message_id)),
    ]))
    targets = []
    visited = set()
    for message_id in expanded:
        while message_id and message_id not in visited:
            visited.add(message_id)
            if _carries_relay_mark(resident_id, message_id):
                targets.extend(facade_id for facade_id, _ in relay_sources_of(resident_id, message_id))
                break
            message_id = _UNMARKED.get((resident_id, message_id))
    return list(dict.fromkeys([*targets, *family_activity.projection_targets(event)]))


_UNMARKED: dict[tuple[str, str], str] = {}
_UNMARKED_LIMIT = 4096


def _carries_relay_mark(resident_id: str, message_id: str) -> bool:
    # business_ref never changes once a message is stored, so a message without
    # a relay mark is remembered and not read again.
    key = (resident_id, message_id)
    if key in _UNMARKED:
        return False
    repository = resident_conversation_stream.get_repository()
    if parse_relay_mark(repository.message_business_ref(resident_id, message_id)) is not None:
        return True
    message = repository.message(resident_id, message_id)
    if message is not None:
        parent = ""
        if source := answered_set(message):
            question = repository.message(resident_id, source)
            parent = _reply_input(question)
            if not parent or not _direct_answer(resident_id, message, question, repository.message(resident_id, parent)):
                return False
        if len(_UNMARKED) >= _UNMARKED_LIMIT:
            _UNMARKED.pop(next(iter(_UNMARKED)))
        _UNMARKED[key] = parent
    return False


def _relay_views(
    links: Mapping[str, Mapping[str, Any]], repository: Any,
    members: dict[str, dict[str, Any]] | None = None,
) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Project selected rounds with one batched state/reply read, preserving input order."""
    if not links:
        return {}
    batch = _RelayBatch(links)
    rounds = resident_mailbox.InputProjection(
        [holder for _, holder in batch.holders.values()], repository).rounds(limit=MAX_PROJECTED_REPLIES)
    _include_question_replies(rounds, repository)
    # A leaf in this relay graph may itself be a facade awaiting admission,
    # rather than a worker with executable input. Read those ledgers together
    # so outer conversations expose the real wait without replaying routing.
    waiting_facades = {rid for _, (rid, mid) in batch.holders.values()
                       if is_facade(batch.record(rid))
                       and rounds[(rid, mid)]["input_state"].get("state") == "queued"}
    waiting_reviews = (get_lineage_data_store().family_quota_reviews.by_keys(waiting_facades)
                       if waiting_facades else {})
    waiting_inputs = {}
    for _, (rid, mid) in batch.holders.values():
        if rid in waiting_facades and rounds[(rid, mid)]["input_state"].get("state") == "queued":
            waiting_inputs.setdefault(rid, set()).add(mid)
    pending_reviews = {rid: _pending_review_views(batch.record(rid), mids, waiting_reviews.get(rid, {}), repository)
                       for rid, mids in waiting_inputs.items()}
    hold_targets = {(rid, str(rounds[(rid, mid)]["input_state"].get("grouped_into_message_id") or mid))
                    for _, (rid, mid) in batch.holders.values()
                    if rounds[(rid, mid)]["input_state"].get("state") == "queued"}
    waiting_holds = get_lineage_data_store().mailbox_holds(hold_targets)
    result = {}
    for message_id, link in links.items():
        via, (member_id, member_message_id) = batch.holders[message_id]
        round_ = rounds[(member_id, member_message_id)]
        state = str(round_["input_state"].get("state") or "queued")
        relay: dict[str, Any] = {
            "resident_id": member_id, **batch.member_view(member_id),
            "message_id": member_message_id, "state": state,
            "relayed_at": str(link.get("relayed_at") or ""),
        }
        if "work" in round_["input_state"]:
            relay["work"] = copy.deepcopy(round_["input_state"]["work"])
        if state == "failed":
            relay["error"] = round_["input_state"].get("error") or {}
        group_id = str(round_["input_state"].get("grouped_into_message_id") or "")
        relay["held"] = state == "queued" and waiting_holds.get((member_id, group_id or member_message_id), False)
        if group_id:
            relay["grouped_into_message_id"] = group_id
        if round_.get("withdrawn"):
            relay["withdrawn"] = True
        if via:
            relay["via"] = [{"resident_id": item, **batch.member_view(item)} for item in via]
        moved = [str(item.get("resident_id") or "") for item in link.get("reassigned_from") or [] if isinstance(item, Mapping)]
        if moved:
            relay["reassigned_from"] = [{"resident_id": item, **batch.member_view(item)} for item in moved if item]
        if members is not None and state in {"queued", "running"}:
            relay.update(input_progress(repository, member_id, group_id or member_message_id, state, members))
        if review_view := pending_reviews.get(member_id, {}).get(member_message_id):
            # Controls refer to the request on its holding facade.
            relay.update({key: value for key, value in review_view.items() if key != "resident_id"})
        result[message_id] = relay, round_["replies"]
    return result


def _facade_reply(
    facade_id: str,
    reply: Mapping[str, Any],
    relay: Mapping[str, Any],
    request_message_id: str,
    *, channel: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    projected = copy.deepcopy(dict(reply))
    # Interactive requests belong to the worker's execution, including their
    # answered/expired state. Project that state before changing authorship.
    resident_conversation_stream.get_repository().tool_status_messages(
        [projected], resident_id=str(relay.get("resident_id") or ""),
    )
    for part in projected.get("content_parts") or []:
        if isinstance(part, dict) and part.get("type") == "resident_handoff_cards":
            repository = resident_conversation_stream.get_repository()
            for card in part["cards"]:
                card["submitted"] = repository.message(str(relay.get("resident_id") or ""), card["selection_message_id"]) is not None
        if isinstance(part, dict) and part.get("type") == "async_questions":
            # The facade shows the member's set as the member has it: open
            # until the member's Conversation holds its answer.
            key = (str(relay["resident_id"]), str(reply["message_id"]))
            states = resident_conversation_stream.get_repository().question_set_states([key], include_withdrawn=True)
            state = states.get(key, "expired")
            if state != "open":
                part["state"] = state
    origin = dict(projected.get("origin") or {})
    origin["sender"] = {"kind": "resident", "id": facade_id}
    projected.update(
        author_id=facade_id,
        origin=origin,
        reply_to_message_id=request_message_id,
        display_reply_to_message_id=request_message_id,
        family_reply={
            **({'request_channel': dict(channel)} if channel else {}),
            "resident_id": str(relay.get("resident_id") or ""),
            "title": str(relay.get("title") or ""),
            "message_id": str(reply.get("message_id") or ""),
            "via": list(relay.get("via") or []),
            **({"reassigned_from": list(relay["reassigned_from"])} if relay.get("reassigned_from") else {}),
            "request_message_id": request_message_id,
            "request_message_ids": [request_message_id],
            "response_input_message_id": str(reply.get("display_reply_to_message_id") or reply.get("reply_to_message_id") or ""),
        },
    )
    if reply.get("conversation_context"):
        # A received message is shown as itself, never as the facade's answer.
        projected["origin"] = copy.deepcopy(reply.get("origin") or {})
        projected["author_id"] = reply.get("author_id", "")
        projected.pop("display_reply_to_message_id", None)
        projected.pop("reply_to_message_id", None)
        if reply.get("reply_to_message_id"):
            projected["reply_to_message_id"] = reply["reply_to_message_id"]
        projected["conversation_context"] = {"request_message_id": request_message_id}
        projected["family_context"] = projected.pop("family_reply")
    return projected


def _member_view(resident_id: str) -> dict[str, str]:
    from ..resident import record_domain as resident_record_domain

    record = resident_record_domain.find_resident_for_admission(resident_id) or {}
    return {"title": str(record.get("title") or "")}


# -- quote replies (decision_c524c775e0be ``quote``, decision_44cf587c1721) -------------


def _quoted_owner(facade: Mapping[str, Any], quoted_id: str) -> str:
    """The member of this Family a quoted message belongs to; "" when it belongs to none.

    A request quoted from this facade - the sender's own included - belongs to
    no member: the member that took it may have been the wrong one, so the
    Router chooses again with the quoted text.
    """

    facade_id = resident_lineage.resident_id(facade)
    stored = resident_conversation_stream.get_repository().message(facade_id, quoted_id)
    if stored is None:
        from .. import personal_history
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

    from management_common.principal.principal_core import message_quote

    if not isinstance(message, Mapping) or not is_facade(facade):
        return ""
    quoted_id = str(message_quote(message).get("message_id") or "")
    member_id = _quoted_owner(facade, quoted_id) if quoted_id else ""
    if not member_id:
        # Inner conversations may hold only the quote's excerpt. Resolve the
        # original outward record through accepted, persisted relay links,
        # never through caller-supplied text or an unverified business_ref.
        repository = resident_conversation_stream.get_repository()
        for holder, source_id in relay_sources_of(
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


# A Resident's request continues with the member of its latest one within this time.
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

    from management_common.principal.principal_core import message_quote

    if not isinstance(message, Mapping) or not is_facade(facade) or message_quote(message).get("message_id"):
        return ""
    author_id = canonical_actor_id(str(message.get("author_id") or ""))
    members = family_member_ids(facade)
    if not RESIDENT_REF.fullmatch(author_id) or author_id in members | {family_steward_id(facade)}:
        return ""
    arrived = _moment(message.get("created_at"))
    if arrived is None:
        return ""
    message_id = str(message.get("message_id") or "")
    recent = sorted(
        ((moment, source_id, link) for source_id, link in relay_links(facade).items()
         if source_id != message_id and (moment := _moment(link.get("relayed_at"))) is not None
         and 0 <= (arrived - moment).total_seconds() <= CONTINUATION_SECONDS),
        key=lambda item: item[0], reverse=True,
    )
    facade_id = resident_lineage.resident_id(facade)
    repository = resident_conversation_stream.get_repository()
    for _relayed_at, source_id, link in recent:
        if not same_actor((repository.message(facade_id, source_id) or {}).get("author_id"), author_id):
            continue
        member_id = str(link.get("resident_id") or "")
        return member_id if member_id in members and _can_take(member_id, message) else ""
    return ""


def routing_snapshot(facade, message):
    """The author's routing policy frozen once on admission, before the Router runs."""
    from . import chat_storage as family_chat_storage
    from ..state_store import get_lineage_data_store
    snapshot = get_lineage_data_store().database.write(lambda c: family_chat_storage.capture(
        c, facade['resident_id'], message.get('author_id', ''), message['message_id']))
    # A process already holding the previous storage owner can still return
    # its excluded_member_ids envelope during a shared-code activation. This
    # is the frozen routing fact, not today's mutable notification preference.
    muted = snapshot.get('muted_member_ids', snapshot.get('excluded_member_ids', []))
    solo = snapshot.get('solo_member_id', '')
    if (not isinstance(muted, list) or any(not isinstance(m, str) or not m for m in muted)
            or not isinstance(solo, str)):
        raise ValueError('Family 路由快照格式无效')
    return {'muted_member_ids': list(muted), 'solo_member_id': solo}


def _unavailable_handoff(facade, message):
    from management_common.resident_handoff_cards import selected_card
    return bool(selected_card(message)) and not quoted_member(facade, message)


def direct_member(facade, message):
    """The member selected by Solo, an explicit quote or continuation; "" for the Router."""
    from management_common.async_questions import answered_set
    from management_common.resident_handoff_cards import selected_card
    quoted = quoted_member(facade, message)
    if selected_card(message) and not quoted:
        raise ValueError("原卡片的发出成员已不可用，未重新路由")
    if resident_domain_port.is_personal_mobile_message(facade, message):
        phone = resident_domain_port.ensure_personal_mobile_member(facade, message['author_id'])
        return quoted or phone
    policy = routing_snapshot(facade, message)
    # Answer cards keep their original execution's reply path.
    if quoted and (answered_set(message) or selected_card(message)):
        return quoted
    if policy['solo_member_id']:
        return policy['solo_member_id']  # Invalid/departed Solo fails; never silently route elsewhere.
    if quoted:
        return quoted
    continued = continued_member(facade, message)
    return continued if continued not in policy['muted_member_ids'] else ''


def _moment(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _can_take(member_id: str, message: Mapping[str, Any]) -> bool:
    """Whether a member still exists and can read the request's images and files."""

    from ..resident import execution_provider as resident_execution_provider
    from ..resident import record_domain as resident_record_domain

    record = resident_record_domain.find_resident_for_admission(member_id)
    if not record or record.get("deleted_at"):
        return False
    capabilities = resident_execution_provider.provider_for(record).capabilities
    kinds = {
        str(part.get("type") or "") for part in message.get("content_parts") or [] if isinstance(part, Mapping)
    }
    return not (("image" in kinds and not capabilities.supports_media) or ("file" in kinds and not capabilities.local_tools))


def facade_for_arrival_call(lineage, component_id, instruction, arguments, event, caller, *, lineage_id):
    """Only the generated Router may route its verified arrival as its facade.

    The capability covers one unchanged delivery with an already addressed
    route. The relay owner checks cancellation, current targets and the
    original author's attachment grants.
    """
    from ..resident import record_domain as resident_record_domain

    if (instruction != "RelayMessage" or event is None or event.type != "resident.message_received"
            or set(arguments) != {"resident_id", "message_id", "member_id"}):
        return ""
    message_id = arguments["message_id"]
    block = family_familize.component_family(lineage, component_id)
    if not block or not any(e["id"] == component_id and e.get("key") == "router"
                            for e in block.get("elements") or []):
        return ""
    facade_id = family_familize.role_of(block, "facade")
    payload = event.payload
    if (event.subject_resident_id != facade_id or payload.get("resident_id") != facade_id
            or arguments.get("resident_id") != facade_id
            or message_id != payload.get("message_id")):
        return ""
    facade = resident_record_domain.find_resident(facade_id)
    if (not is_facade(facade) or facade.get("deleted_at")
            or facade.get("lineage_id") != lineage_id
            or facade["family"]["family_id"] != block["id"]):
        return ""
    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if (not message or message.get("role") != "user"
            or not same_actor(message.get("author_id"), caller)):
        return ""
    direct = direct_member(facade, message)
    if payload.get("direct_member_id"):
        return facade_id if direct == arguments["member_id"] == payload["direct_member_id"] else ""
    quoted = quoted_member(facade, message)
    if quoted and quoted == direct:
        return facade_id if quoted == arguments["member_id"] == payload.get("quoted_member_id") else ""
    continued = continued_member(facade, message)
    return facade_id if continued and continued == direct == arguments["member_id"] == payload.get("continued_member_id") else ""


def announce_member_retitle(resident_id: str, previous: str, title: str, actor: str) -> bool:
    """A member's new title names the work it gets from now on; its steward writes that down.

    The Router ranks a member's title above what its summary says it has
    done, so renaming a member is how an owner assigns it a duty.  The
    steward hears the rename from the facade and brings the routing guide
    and the memory roster in line; its own renames need no note to itself.
    Returns whether the steward was told.
    """

    record = family_familize.find_record(resident_id)
    lineage_id = resident_lineage.lineage_id(record) if record else ""
    if not lineage_id or not title or title == previous:
        return False
    try:
        definition = get_lineage_data_store().lineage_definition(lineage_id)
    except KeyError:
        return False
    renamer_id = canonical_actor_id(actor)
    for block in family_familize.family_blocks(definition):
        if resident_id not in family_familize.member_ids(block):
            continue
        steward_id = family_familize.role_of(block, "steward")
        if not steward_id or steward_id == renamer_id:
            return False
        renamer = str(family_familize.find_record(renamer_id).get("title") or "") if renamer_id.startswith("resident_") else ""
        tell_steward(family_familize.role_of(block, "facade"), steward_id, actor, (
            f"结构信号：{f'{renamer}（{renamer_id}）' if renamer else renamer_id} 把成员「{previous or resident_id}」"
            f"（{resident_id}）的标题改为「{title}」。成员标题代表明确分工，Router 下次读取当前标题；"
            "请核对受影响成员的职责和协作关系，必要时挂一条下一轮背景更新，不撰写重复的路由指引。"
            + ("owner 改过的标题以 owner 为准，不要改回。" if not renamer_id.startswith("resident_") else "")
        ), task_trigger="organization")
        return True
    return False
