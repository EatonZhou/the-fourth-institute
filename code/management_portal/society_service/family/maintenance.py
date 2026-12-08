"""Run only Family duties whose durable per-input deadline has arrived."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from hashlib import sha256
from .. import background_tasks as tasks

from . import maintenance_store as storage
from ..state_store import get_lineage_data_store
from ..resident import conversation_stream, held_infos
from ..resident.handoff import deliver_resident_message
from ..lineage.human_notifications import create_notification


def context(c, item):
    row = c.execute(
        f"""SELECT f.lineage_id,f.human_familizer_id,front.resident_id AS facade,
        steward.resident_id AS steward,router.resident_id AS router,l.created_by AS lineage_creator, f.policy_enabled AS enabled, coalesce(f.policy_queue_threshold,1) AS queue_threshold
        FROM families f JOIN lineages l USING(lineage_id)
        JOIN family_residents front ON front.family_id=f.family_id AND front.role='facade'
        JOIN family_residents router ON router.family_id=f.family_id AND router.role='router'
        JOIN family_residents steward ON steward.family_id=f.family_id AND steward.role='steward'
        JOIN family_residents member ON member.family_id=f.family_id
        JOIN {tasks.table()} job ON job.kind=%s AND job.task_id=%s AND job.state='running'
          AND job.lease_owner=%s AND job.attempts=%s AND job.lease_until>now()
        WHERE f.family_id=%s AND member.resident_id=%s
 AND (%s<>'recovery' OR NOT EXISTS (
              SELECT 1 FROM resident_mailbox m WHERE m.resident_id=member.resident_id
              AND m.message_id=%s AND m.place='info'))""",
        (tasks.DUTY, item["task_id"], item["lease"], item["generation"],
         item["family_id"], item["resident_id"], item["kind"], item["message_id"]),
    ).fetchone()
    return dict(row) if row is not None else None


def identity(item, attempt):
    fields = [str(item[k]) for k in storage.KEY_FIELDS]
    return "msg_" + sha256(("\0".join([*fields, str(attempt)])).encode()).hexdigest()[:32]


def send(family, target, ref, envelope, policy="enqueue_and_trigger"):
    message_id = envelope["message_id"]
    key = message_id
    attempt = 1
    with get_lineage_data_store().database.read() as c:
        # A recreated duty can start at attempt one again. Follow the durable
        # DeliverMessage attempts for this notice, using indexed key lookups.
        received = c.execute("""
            SELECT 1 FROM conversation_input_states WHERE resident_id=%s AND message_id=%s
            UNION ALL SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s LIMIT 1
        """, (target, message_id, target, message_id)).fetchone()
        while True:
            prior = c.execute("""
                SELECT status,error_json->>'commit_state' AS outcome FROM instruction_executions
                WHERE instruction='DeliverMessage' AND caller=%s AND request_key=%s
            """, (family["facade"], key)).fetchone()
            if not prior:
                break
            if received and (prior["status"] == "committed" or prior["outcome"] == "committed"):
                # Let the ISA check the original request fingerprint on replay.
                break
            if prior["status"] == "executing" or prior["outcome"] == "unknown":
                # The owner reconciles this exact request, including its target evidence.
                break
            attempt += 1
            key = f"{message_id}:{attempt}"
    deliver_resident_message(
        actor=family["facade"],
        identity={"resident_id": target},
        business_ref="duty/" + ref,
        message=envelope,
        activation_policy=policy,
        idempotency_key=key,
    )


def envelope(identifier, text):
    return {"message_id": identifier, "content_parts": [{"type": "text", "text": text}]}


def reserve_notice(c, item, family, identifier, attempt, brief):
    key = tuple(item[k] for k in storage.KEY_FIELDS)
    if not owns(c, item):
        return None
    return storage.reserve(c, *key[:3], identifier, family["steward"], attempt, brief)


def owns(c, item):
    attempt = {"kind": tasks.DUTY, "task_id": item["task_id"],
               "lease_owner": item["lease"], "attempts": item["generation"]}
    return tasks.store.lock_attempt(c, attempt, state="running")


def reviewed_failure(repo, notice, source):
    """Only reuse a completed review of the same, unchanged terminal input."""
    from .message_facts import message_time

    target, mid = notice["steward"], notice["notice_id"]
    failed_at = message_time(source.get("updated_at"))
    sent_at = message_time((repo.message(target, mid) or {}).get("created_at"))
    if failed_at is None or sent_at is None or failed_at > sent_at:
        return False
    review = repo.input_state(target, mid)
    return review.get("state") == "completed" and bool(review.get("reply_message_ids"))


def review_disposition(repo, notice, message_id):
    from .message_facts import text_parts
    from .tasks import delivery_confirmation_line, recovery_closure_line

    steward, review_id = notice["steward"], notice["notice_id"]
    review = repo.input_state(steward, review_id)
    if review.get("state") != "completed" or not review.get("reply_message_ids"):
        return None
    reply = repo.message(steward, review["reply_message_ids"][-1]) or {}
    if (reply.get("role"), reply.get("author_id"), reply.get("reply_to_message_id")) != (
        "agent", steward, review_id
    ):
        return None
    lines = "\n".join(text_parts(reply)).strip().splitlines()
    if len(lines) > 1:
        if lines[-1].strip() == delivery_confirmation_line(message_id):
            return "delivered"
        if lines[-1].strip() == recovery_closure_line(message_id):
            # Older prompts also allowed closing the incident after fixing the system.
            return "closed"
    return None


def steward_duty_disposition(database, repo, family, family_id, message_id, state):
    from management_common.actor_identity import same_actor
    from ..resident_context import work_summary

    steward, facade = family["steward"], family["facade"]
    original = repo.messages.stored_messages_many([(steward, message_id)]).get((steward, message_id)) or {}
    if original.get("role") != "user" or not same_actor(original.get("author_id"), facade):
        return None
    ref = original.get("business_ref")
    if ref == "duty/family-queue":
        from .storage import members_of

        with database.read() as c:
            members = members_of(c, family_id)
        snapshots = repo.state_snapshots(members) if members else {}
        cleared = all(
            isinstance((count := snapshots.get(rid, {}).get("state", {}).get("queued_count")), int)
            and count <= family["queue_threshold"] for rid in members
        )
        return "closed" if cleared else None
    if ref not in work_summary.ROLLUP_RECEIPT_REFS:
        return None
    if family.get("enabled") is not None and "summary" not in family["enabled"]:
        return "closed"
    current = work_summary.get_facade_summary_inputs(facade, facade, overview_only=True)
    if not current["needs_update"]:
        return "closed"
    notification = current["notification"]
    if notification["message_id"] == message_id:
        return None
    delivery = current["notification_delivery"]["status"]
    if delivery == "unsubmitted":
        if state.get("intake_state") == "closed" or state.get("queued_count") or state.get("work_state", "idle") != "idle":
            return "waiting"
        submit_rollup(family, notification)
        return "closed"
    return "closed" if delivery == "accepted" else None


def recover(database, repo, item, family, states):
    rid, mid = item["resident_id"], item["message_id"]
    source = repo.input_statuses_by_id([(rid, mid)]).get((rid, mid), {})
    status = source.get("state")
    if rid == family["facade"] and status == "queued":
        # A failed routing path can precede a member receipt.
        from . import recovery
        from ..resident.record_domain import find_resident

        facade = find_resident(rid)
        if facade:
            # Older admissions can have a durable target and initiator but no
            # follow-up task. Reconcile only the original member's acceptance.
            from .. import relay_domain
            relay = get_lineage_data_store().family_relays.get(
                family["lineage_id"], rid, sections=["pending_deliveries"], messages=[mid])
            pending = relay.get("pending_deliveries", {}).get(mid)
            if pending and pending.get("initiated_by") and pending.get("member_id"):
                settled = relay_domain.reconcile_relay(rid, mid, pending["member_id"], pending["initiated_by"])
                if settled and settled["status"] == "relayed":
                    return "closed"
            projected = recovery.request_status(facade, mid)["state"]
            if projected == "routing":
                from . import routing_policy

                message = repo.message(rid, mid)
                if message and (solo := routing_policy.routing_snapshot(facade, message)["solo_member_id"]):
                    from .chat_preferences import solo_route
                    from .roster import is_relay_target

                    hop = solo_route(facade, solo)
                    if is_relay_target(facade, hop) and relay_domain.target_status(
                            facade, hop, message=message)["reason"] == "quota_threshold":
                        return "waiting"
            status = "queued" if projected == "routing" else projected
    if status in {None, "missing", "completed", "cancelled"}:
        return "closed"
    if status == "running" or (status == "queued" and states[rid].get("intake_state", "open") == "open"):
        return "progressing"
    if status == "queued" and rid == family["steward"]:
        # A queued request has not failed. Role quota handling owns the
        # shared blocker; recovery should not alert once per waiting input.
        return "waiting"
    if states[family["facade"]].get("intake_state") == "closed":
        return "waiting"
    if status == "queued" and rid != family["facade"]:
        from ..resident import catalog
        from ..domain_ports import resident_domain_port

        records = catalog.get_catalog().get_identity_records([rid])
        if records and (records[0].get("intake_open") or resident_domain_port.recheck_quota_closed_intake(records[0])):
            return "progressing"
        if records:
            from ..resident.intake_reason import close_reason

            if close_reason(records[0].get("intake_transition_id")) == "quota_threshold":
                from ..resident.record_domain import find_resident
                from .relay_ledger import relay_source_of
                from .routing_policy import is_solo_target

                if origin := relay_source_of(rid, mid):
                    facade = find_resident(origin[0])
                    facade_message = repo.message(*origin)
                    if facade and facade_message and is_solo_target(facade, facade_message, rid):
                        return "waiting"
    with database.read() as c:
        slot = tasks.current(c, tasks.NOTICE, [item["family_id"]])
        notice = storage.live_notice(slot)
    if notice and (notice["resident_id"], notice["message_id"]) != (rid, mid):
        # Only a member asking for the Steward's review needs the Family slot.
        # An unrelated review may stay open for days.
        if rid != family["steward"]:
            return "waiting"
        notice = None
    receipt = None
    if notice:
        key = (notice["steward"], notice["notice_id"])
        receipt = repo.input_statuses_by_id([key]).get(key, {}).get("state")
        if receipt in {"queued", "running"} and notice["steward"] == family["steward"]:
            return "waiting"
    attempts = max(item["recovery_notices"], notice["attempt"] if notice and receipt else 0)
    replay = notice and receipt is None and notice["steward"] == family["steward"]
    reviewed = (receipt == "completed" and source.get("state") == status == "failed"
                and notice["steward"] == family["steward"] and reviewed_failure(repo, notice, source))
    if reviewed:
        disposition = review_disposition(repo, notice, mid)
        if disposition == "delivered":
            applied = repo.inputs.resolve_verified_delivery(
                rid, mid, source["updated_at"], notice["steward"], notice["notice_id"]
            )
            return "closed" if applied else "waiting"
        if disposition == "closed":
            return "closed"
    if rid == family["steward"] and status == "failed":
        disposition = steward_duty_disposition(database, repo, family, item["family_id"], mid, states[rid])
        if disposition:
            return disposition
    if reviewed or (attempts >= 3 and not replay) or (rid == family["steward"] and status == "failed") or receipt in {"failed", "cancelled"}:
        from .owners import recovery_recipients
        recipients = recovery_recipients({"resident_id": rid, "lineage_id": family["lineage_id"],
                                          "family": {"family_id": item["family_id"]}}, repo.message(rid, mid))
        text = f"原请求 {mid} 由 {rid} 承接，输入状态 {status}。Family 恢复通知次数：{attempts}。"
        if source.get("state") == status == "failed":
            code = (source.get("error") or {}).get("code")
            if code:
                text += f" 失败原因：{code}。"
            if source.get("updated_at"):
                text += f" 原输入更新时间：{source['updated_at']}。"
        if reviewed:
            text += f" Steward 已提交复核结果，见 {notice['steward']} 的输入 {notice['notice_id']}。"
        notice_id = identity(item, "escalation")
        if recipients:
            logging.getLogger(__name__).warning(
                "Family recovery assistance notification paused (%s, %s): %s",
                item["family_id"], notice_id, text,
            )
        else:
            send(family, family["router"], "family-escalation", envelope(notice_id, text))
        return "closed"
    if states[family["steward"]].get("intake_state") == "closed":
        return "waiting"
    attempt = attempts + 1
    identifier = identity(item, attempt)
    if replay:
        attempt, identifier = notice["attempt"], notice["notice_id"]
    brief = task_text(
        family, "recovery", {"resident_id": rid, "message_id": mid, "state": status, "attempt": attempt}
    )
    pending = database.write(lambda c: reserve_notice(c, item, family, identifier, attempt, brief))
    if not pending:
        return "waiting"
    send(family, family["steward"], "family-recovery", envelope(identifier, pending["brief"]))
    return "requested"


def task_text(family, trigger, facts):
    from . import tasks
    from ..resident.record_domain import find_resident

    return tasks.render(find_resident(family["steward"]), trigger, facts)


def summarize(family, rid, mid, steward):
    from ..resident_context import work_summary

    facade = family["facade"]
    view = work_summary.maintenance_view(facade, rid)
    if mid in view.get("missing_message_ids", []) and view.get("reminder"):
        send(family, rid, "work-summary-reminder", view["reminder"], "attach_to_next")
    if steward.get("work_state") != "idle" or steward.get("queued_count"):
        return "waiting"
    inputs = work_summary.get_facade_summary_inputs(facade, facade, overview_only=True)
    if not inputs["needs_update"]:
        return "closed"
    receipt = inputs["notification_delivery"]["status"]
    if receipt == "accepted":
        return "closed"
    if receipt != "unsubmitted":
        return "waiting"
    submit_rollup(family, inputs["notification"])
    return "closed"


def submit_rollup(family, notification):
    from ..resident_context import work_summary

    facade = family["facade"]
    try:
        send(family, family["steward"], "family-work-summary", notification)
    except Exception:
        current = work_summary.get_facade_summary_inputs(facade, facade, overview_only=True)
        if (current.get("notification", {}).get("message_id") != notification["message_id"]
                or current.get("notification_delivery", {}).get("status") != "accepted"):
            raise


def process(database, item):
    rid, mid = item["resident_id"], item["message_id"]
    with database.read() as c:
        family = context(c, item)
    duty = "review" if item["kind"] == "review_notice" else item["kind"]
    if not family or (family["enabled"] is not None and duty not in family["enabled"]):
        return "closed"
    repo = conversation_stream.get_repository()
    ids = list(dict.fromkeys([rid, family["facade"], family["steward"]]))
    states = {k: v.get("state", {}) for k, v in repo.state_snapshots(ids).items()}
    if len(states) != len(ids):
        return "waiting"
    if states[family["steward"]].get("intake_state") == "closed":
        return "waiting"
    if item["kind"] == "recovery":
        return recover(database, repo, item, family, states)
    if states[family["facade"]].get("intake_state") == "closed":
        return "waiting"
    if item["kind"] == "queue":
        count = states[rid].get("queued_count", 0)
        if count <= family["queue_threshold"]:
            return "closed"
        target = family["steward"]
        identifier = identity(item, 0)
        if repo.message_business_ref(target, identifier) == "duty/family-queue":
            return "closed"
        notice = item["frozen_notice"]
        if not notice:
            proposed = envelope(identifier, task_text(family, "queue", {"resident_id": rid, "queue_length": count}))
            def freeze(c):
                if owns(c, item):
                    tasks.store.record(c, tasks.DUTY, item["task_id"], merge={"payload": {"frozen_notice": proposed}}, touch=False)
                    return proposed
            notice = database.write(freeze)
            if not notice:
                return "waiting"
        send(family, target, "family-queue", notice)
        return "closed"
    if item["frozen_notice"]:
        if rid == family["steward"] and (rid, mid) not in repo.input_statuses_by_id([(rid, mid)]):
            steward = states[rid]
            if steward.get("work_state") != "idle" or steward.get("queued_count"):
                return "waiting"
            send(family, rid, "family-review", item["frozen_notice"])
        return "reviewed"
    message = repo.message(rid, mid)
    if (
        not message
        or message.get("role") != "user"
        or repo.message_business_ref(rid, mid).startswith("duty/")
        or held_infos.is_info({"resident_id": rid}, mid)
    ):
        return "closed"
    steward = states[family["steward"]]
    if item["kind"] == "summary":
        return summarize(family, rid, mid, steward)
    deadline = item["review_until"].astimezone(timezone.utc).isoformat()
    identifier = identity({**item, "resident_id": family["steward"], "message_id": deadline}, 0)
    key = (item["family_id"], family["steward"], identifier, "review_notice")
    with database.read() as c:
        exists = tasks.current(c, tasks.DUTY, key)
    if not exists:
        notice = envelope(identifier, task_text(family, "review", {"facade": family["facade"], "activity_until": deadline}))
        database.write(lambda c: storage.enqueue(c, *key, roles=["steward"], frozen_notice=notice))
    return "reviewed"


def run(task_id, payload):
    job = tasks.store.current_attempt()
    key = payload["key"]
    item = {**payload, **dict(zip(storage.KEY_FIELDS, key)), "task_id": task_id,
            "recovery_notices": job["progress"].get("recovery_notices", 0),
            "generation": job["attempts"], "lease": job["lease_owner"]}
    if item.get("review_until"):
        item["review_until"] = datetime.fromisoformat(item["review_until"])
    database = get_lineage_data_store().database
    from management_common.operation.errors import OperationError
    try:
        result = process(database, item)
    except OperationError as exc:
        # Only a domain failure ends the duty and tells its owner. A code error
        # (ValueError, AttributeError, ...) propagates: the task scanner logs it
        # and retries with backoff, and the deadline's expiry releases the slot.
        from management_common.tasks.attempts import TaskFailure, TaskRetry
        from .owners import recovery_contact

        reason = f"{exc.code}: {exc}"
        if exc.failure_payload()["retryable"]:
            return TaskRetry(min(300, 2 ** min(job["attempts"], 9)), reason)
        logging.getLogger(__name__).warning("Family duty %s failed: %s", task_id, reason)

        def report_failure(c):
            if not owns(c, item):
                return
            family = context(c, item)
            if family:
                owner = recovery_contact(family, {"created_by": family["lineage_creator"]})
                if owner:
                    create_notification(
                        family["lineage_id"], title="Family 值守任务失败",
                        message=f"{item['family_id']} 的 {item['kind']} 任务 {task_id} 失败。{reason}",
                        recipients=[owner], severity="error", created_by=family["facade"],
                        notification_id=identity(item, "terminal-failure"),
                    )
            if item["kind"] == "recovery":
                storage.release_slot(c, key, progressing=False)

        database.write(report_failure)
        return TaskFailure(reason)

    def settle(c):
        gate = c.execute("SELECT intake_open FROM residents WHERE resident_id=(SELECT resident_id "
                         "FROM family_residents WHERE role='steward' AND family_id=%s) FOR SHARE",
                         (key[0],)).fetchone()
        if not owns(c, item):
            return
        if item["kind"] == "recovery":
            slot = tasks.current(c, tasks.NOTICE, key[:1], writing=True)
            notice = slot["payload"] if slot else {}
            if result in {"requested", "progressing"} and (notice.get("resident_id"), notice.get("message_id")) == tuple(key[1:3]):
                tasks.store.record(c, tasks.DUTY, task_id, touch=False,
                                   merge={"progress": {"recovery_notices": max(item["recovery_notices"], notice["attempt"])}})
            if result in {"closed", "progressing"}:
                storage.release_slot(c, key, progressing=result == "progressing")
        if result in {"closed", "reviewed"}:
            tasks.store.finish(c, job, result_ref={"status": result})
        else:
            if result == "waiting" and gate and not gate["intake_open"]:
                tasks.store.finish(c, job, delay=300)
                tasks.store.record(c, tasks.DUTY, task_id, values={"next_attempt_at": job["deadline_at"]},
                                   merge={"progress": {"waiting_for_steward": True}},
                                   match=tasks.store.Match(states=("queued",)))
            else:
                tasks.store.finish(c, job, delay=300)
    database.write(settle)
    if result not in {"closed", "reviewed"}:
        return 300
