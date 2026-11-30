"""Family task dispatch, with first-request snapshots for idempotent admission.

``dispatch`` sends a trigger's task to the Family role that handles it.  The
intent records what was requested and rendered, before delivery.  Message and
execution state remain owned by Resident intake; this is not a work queue.
"""
from __future__ import annotations

from management_common.canonical_json import canonical_json
import copy
import json
import re
from string import Template

from . import familize as family_familize, tasks as family_tasks


class FamilyTaskTargetChanged(ValueError):
    """The role changed after the caller captured its task intent."""


def _context(record: dict) -> tuple[dict, dict]:
    return family_familize.read_family(record["lineage_id"], record["family"]["family_id"], record["resident_id"])


def request_tasks(facade, message_ids):
    """Read exact role-task owners for these requests, without dispatching them."""
    if not message_ids:
        return []
    from management_common.location_records import located_record
    from ..state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            "SELECT message_id, intent_json FROM family_task_dispatches WHERE lineage_id=%s "
            "AND intent_json->'request'->>'facade'=%s "
            "AND intent_json->'request'->'facts'->>'message_id'=ANY(%s)",
            (facade['lineage_id'], facade['resident_id'], list(message_ids)),
        ).fetchall()
    return [{"message_id": row["message_id"], **located_record(row["intent_json"])["request"]}
            for row in rows]


def accepted_receipt(facade_id, target_id, trigger, message_id, *, family_id, facts):
    """Verify a persisted dispatch and intake receipt without admitting it again."""
    from management_common.location_records import located_record
    from ..resident import conversation_stream as resident_conversation_stream, record_domain as resident_record_domain
    from ..state_store import get_lineage_data_store

    facade = resident_record_domain.find_resident(facade_id)
    with get_lineage_data_store().database.read() as connection:
        row = connection.execute("SELECT intent_json FROM family_task_dispatches "
                                 "WHERE lineage_id=%s AND message_id=%s",
                                 (facade["lineage_id"], message_id)).fetchone()
    if row is None:
        return None
    intent = located_record(row["intent_json"])
    expected_facts = copy.deepcopy(facts)
    expected_facts.update(facade=facade_id, lineage_id=facade["lineage_id"], family_id=family_id)
    expected = {"facade": facade_id, "target": target_id, "trigger": trigger,
                "facts": expected_facts, "business_ref": f"duty/family-{trigger}"}
    if canonical_json(intent["request"], ensure_ascii=True, compact=False) != canonical_json(expected, ensure_ascii=True, compact=False):
        from ..resident.message_contract import MessageIdentityConflict
        raise MessageIdentityConflict("Family task receipt refers to a different request")
    repository = resident_conversation_stream.get_repository()
    try:
        repository.input_state(target_id, message_id)
    except KeyError:
        return None
    _validate_original(repository, target_id, facade_id, message_id, intent["text"], expected["business_ref"])
    return {"resident_id": target_id, "message_id": message_id, "accepted": True}


def _validate_original(repository, target_id, facade_id, mid, text, business_ref):
    return _match_original(repository.stored_message(target_id, mid),
                           lambda _stored, candidate: repository.validate_message_identity(target_id, candidate),
                           facade_id, mid, text, business_ref)


def _match_original(stored, validate, facade_id, mid, text, business_ref):
    from ..resident import input_queue_domain as resident_input_queue_domain, message_contract as resident_message_contract
    from ..resident.conversation_records import message_from_storage

    if stored is None:
        return None, None
    original = message_from_storage(stored)
    stored_ref = stored.get("business_ref")
    ref_matches = str(stored_ref or "").strip() == business_ref
    if original.get("author_id") != facade_id or not ref_matches:
        raise resident_message_contract.MessageIdentityConflict("Family task message_id belongs to another task")
    candidate = resident_input_queue_domain.build_message(
        "user", text, facade_id, message_id=mid, created_at=original["created_at"],
    )
    if "origin" in original:
        candidate["origin"] = copy.deepcopy(original["origin"])
    else:
        candidate.pop("origin", None)
    validate(stored, candidate)
    return original, candidate


def _legacy_text(target, trigger, facts, original, text):
    """Match the known template; only its guide digest may have changed.

    The task facts and every literal/path remain exact. This recognizes a
    presentation version in a known slot, never extracts facts from a prompt.
    """
    from ..resident import message_contract as resident_message_contract

    body, block = _context(target)
    entry = family_tasks.configured(body, block).get(trigger)
    identifiers = Template(entry["prompt"]).get_identifiers() if entry else []
    if "facts" not in identifiers:
        raise resident_message_contract.MessageIdentityConflict("Legacy Family task has no verifiable request snapshot")
    parts = original.get("content_parts") or []
    if "guide_version" not in identifiers or len(parts) != 1 or parts[0].get("type") != "text":
        return text
    old_text = parts[0].get("text", "")
    marker = "__family_legacy_guide_digest__"
    while marker in text or marker in old_text:
        marker += "_"
    pattern = re.escape(family_tasks.render(target, trigger, facts, guide_version=marker))
    pattern = pattern.replace(re.escape(marker), r"(?P<guide_version>[0-9a-f]{12})", 1)
    pattern = pattern.replace(re.escape(marker), r"(?P=guide_version)")
    return old_text if re.fullmatch(pattern, old_text) else text


def recover_dispatch(facade_id: str, trigger: str, actor: str, *, message_id: str = "", **arguments):
    """Reconcile a stopped ISA call only from its durable, fixed task intent.

    No intent/no stable identity remains unknown. Current authorization and
    role checks still apply, and normal admission verifies the entire frozen
    request and its intake receipt before attempting any delivery.
    """
    if not message_id:
        return None
    from management_common.location_records import located_record
    from ..resident import message_contract as resident_message_contract, record_domain as resident_record_domain
    from ..state_store import get_lineage_data_store

    facade = resident_record_domain.find_resident(facade_id)
    with get_lineage_data_store().database.read() as connection:
        row = connection.execute("SELECT intent_json FROM family_task_dispatches WHERE lineage_id=%s AND message_id=%s",
                                 (facade["lineage_id"], message_id)).fetchone()
    if row is None:
        return None
    intent = located_record(row["intent_json"])
    try:
        return dispatch(facade_id, trigger, actor, message_id=message_id,
                        expected_target_id=intent["request"]["target"], **arguments)
    except (FamilyTaskTargetChanged, resident_message_contract.MessageIdentityConflict):
        # Never redirect an old task or replace its frozen envelope.
        return None


def dispatch(facade_id: str, trigger: str, actor: str, *, facts: dict | None = None,
             message_id: str = "", source_message_id: str = "", event: dict | None = None,
             expected_target_id: str = "") -> dict:
    from . import facade as family_facade
    from ..resident import record_domain as resident_record_domain
    facade = resident_record_domain.find_resident(facade_id)
    if not family_facade.is_facade(facade) or trigger not in family_tasks.TASKS:
        raise ValueError("未知 Family 或工作触发类型")
    body, block = _context(facade)
    family = block["family"]
    if actor not in {family["facade"], family["steward"], family["router"]}:
        # Dispatch is the Family's own mechanism; no instruction grants it to other callers.
        from ..resident import access as resident_access

        raise resident_access.manage_refusal(facade)
    role = family_tasks.TASKS[trigger][1]
    if expected_target_id and family[role] != expected_target_id:
        raise FamilyTaskTargetChanged("Family task role changed before admission")
    target = resident_record_domain.find_resident(family[role])
    facts = copy.deepcopy(facts or {})
    if source_message_id:
        facts["message_id"] = source_message_id
    facts.update(facade=facade_id, lineage_id=facade["lineage_id"], family_id=block["id"])
    if event:
        facts["event"] = {k: event[k] for k in ("id", "event_id", "type", "subject_resident_id") if k in event}
        facts["event"].update({k: v for k, v in (event.get("payload") or {}).items()
                               if k in {"resident_id", "message_id", "queue_count", "pressure_metric",
                                        "pressure_threshold", "pressure_value", "oldest_wait_seconds"}})
    if trigger == "route":
        # A Lineage can contain nested Families. Expose this layer's exact
        # routing boundary instead of making the Router infer it from the graph.
        facts["routing"] = {"members": list(family["members"]), "steward": family["steward"],
            "constraint": "target 只能是本层 members 中的直接成员或本层 steward。成员若为嵌套 Family，"
                          "选择其门面，由该 Family 继续路由；不要选择其内部 Router、Steward 或成员。"}
        mid = str(facts.get("message_id") or "")
        if not mid:
            raise ValueError("路由任务必须绑定原消息")
        from ..resident import conversation_stream as resident_conversation_stream
        message = resident_conversation_stream.get_repository().message(facade_id, mid)
        if message is None:
            raise KeyError("门面原消息不存在")
        from . import chat_preferences as family_chat_preferences, quota as family_quota
        policy = family_facade.routing_snapshot(facade, message)
        direct = family_facade.direct_member(facade, message)
        if direct:
            return family_quota.relay_message(facade_id, mid, direct, actor)
        from . import continuation as family_continuation
        facts['previous_round'] = family_continuation.previous_round(facade, message)
        facts['routing']['members'] = family_chat_preferences.allowed(facade, policy)
        facts['routing']['chat_preferences'] = policy
        facts['routing']['constraint'] += ' Solo/Mute 是原发送者的路由约束，不能自动选择被排除的成员。'
        if policy['muted_member_ids'] and not facts['routing']['members']:
            raise ValueError('当前所有成员已 Mute，请先允许至少一个成员自动路由，或进入成员 Solo')
        facts.update(sender=message.get("author_id"), content=message.get("content_parts"))
        if message.get("quote"):
            facts["quote"] = message["quote"]
        return deliver(facade, target, trigger, facts, actor,
            business_ref=f"family-route/{facade_id}/message/{mid}", message_id=message_id)
    ref = f"duty/family-{trigger}"
    if trigger == "route_review":
        from ..resident import conversation_stream as resident_conversation_stream
        mid = str(facts.get("message_id") or "")
        if not mid or not resident_conversation_stream.get_repository().message(facade_id, mid):
            raise ValueError("路由复核必须绑定门面原消息")
        ref = f"family-review/{facade_id}/message/{mid}"
    return deliver(facade, target, trigger, facts, actor,
        business_ref=ref, message_id=message_id)


def deliver(facade, target, trigger, facts, actor, *, business_ref, message_id=""):
    from management_common.location_records import located_record
    from management_common.operation.identity import operation_identity_scope
    from management_common.principal.principal_core import OperationIdentity
    from .. import invariant_locks; from ..resident import conversation_stream as resident_conversation_stream
    from ..resident import execution_work as resident_execution_work, intake_domain as resident_intake_domain
    from ..resident import message_contract as resident_message_contract
    from ..state_store import get_lineage_data_store

    mid = resident_message_contract.message_identity(message_id)
    lineage_id, facade_id, target_id = facade["lineage_id"], facade["resident_id"], target["resident_id"]
    # JSON normalization gives object key order no semantic significance and
    # rejects non-finite/unsupported values before any intent is persisted.
    request = json.loads(json.dumps({"facade": facade_id, "target": target_id, "trigger": trigger,
                                    "facts": facts, "business_ref": business_ref}, allow_nan=False))
    with invariant_locks.catalog_lock(f"family-task-{lineage_id}-{mid}", operation="dispatch Family task"):
        database = get_lineage_data_store().database
        with database.read() as connection:
            row = connection.execute("SELECT intent_json FROM family_task_dispatches "
                                     "WHERE lineage_id=%s AND message_id=%s", (lineage_id, mid)).fetchone()
        intent = located_record(row["intent_json"]) if row else None
        repository = resident_conversation_stream.get_repository()
        if intent is not None:
            # Python considers 1 == True. JSON requests must retain their
            # types while ignoring only object-key ordering.
            if canonical_json(intent["request"], ensure_ascii=True) != canonical_json(request, ensure_ascii=True):
                raise resident_message_contract.MessageIdentityConflict("Family task message_id refers to a different request")
        else:
            prior = repository.message(target_id, mid)
            render_facts = copy.deepcopy(facts)
            text = family_tasks.render(target, trigger, render_facts)
            if prior is not None:
                text = _legacy_text(target, trigger, facts, prior, text)
            original, _candidate = _validate_original(repository, target_id, facade_id, mid, text, business_ref)
            initiator = actor
            if original is not None:
                # Legacy inputs have no structured request snapshot. Adopt only
                # an original-envelope match from the known facts-bearing
                # template, preserving its historical guide digest as well.
                initiator = str(((original.get("origin") or {}).get("initiated_by") or {}).get("id") or facade_id)
            intent = {"request": request, "text": text, "initiated_by": initiator}
            # Volatile preparation belongs to the winning rendered input, not
            # the caller's immutable request identity. Replays reuse this text
            # without fresh state/summary reads, including concurrent callers.
            if render_facts != facts:
                intent["rendered_facts"] = render_facts
            # Commit the winning request before attempting admission. A process
            # interruption resumes this same intent, never a freshly rendered one.
            database.write(lambda connection: connection.execute(
                "INSERT INTO family_task_dispatches VALUES (%s,%s,%s)",
                (lineage_id, mid, json.dumps(intent, ensure_ascii=False, allow_nan=False)),
            ))
        original, candidate = _validate_original(
            repository, target_id, facade_id, mid, intent["text"], business_ref,
        )
        if original is not None and resident_intake_domain.existing_resident_delivery(
            target_id, candidate, bound_job=resident_execution_work.read(target), require_execution_binding=True,
        ):
            return {"resident_id": target_id, "message_id": mid, "accepted": True}
        # dispatch already authorized the current caller. Only the historical
        # message origin is frozen; its ISA invocation keeps its own caller.
        with operation_identity_scope(OperationIdentity.for_actor(facade_id, initiated_by=intent["initiated_by"])):
            source = repository.message(facade_id, facts.get("message_id", "")) if trigger in ("route", "route_review") else None
            channel = ((source or {}).get("origin", {}).get("channel") or {}).get("kind", "")
            return resident_intake_domain.deliver_resident_message_content(
                target_id, facade_id, intent["text"], business_ref=business_ref, message_id=mid,
                channel=channel,
            )
