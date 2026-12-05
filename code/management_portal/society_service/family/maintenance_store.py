"""Durable Family duties. Each deadline belongs to one input and disappears with it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from .. import background_tasks as tasks
from management_common.json_columns import json_text

KEY_FIELDS = ("family_id", "resident_id", "message_id", "kind")


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS family_low_quota_notices (
        family_id text NOT NULL, resident_id text NOT NULL, account_id text NOT NULL,
        notice_id text NOT NULL, brief text NOT NULL, delivered boolean NOT NULL DEFAULT false,
        PRIMARY KEY(family_id,resident_id,account_id),
        FOREIGN KEY(family_id,resident_id) REFERENCES family_residents ON DELETE CASCADE)""")
    install_membership_cleanup(c)
    migrate(c)


def install_membership_cleanup(c):
    """Rows formerly removed by the membership FK terminate in the removal transaction."""
    c.execute(f"""CREATE OR REPLACE FUNCTION retire_family_member_tasks() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        UPDATE {tasks.table()} SET state='cancelled',lease_owner=NULL,lease_until=NULL,ended_at=now(),updated_at=now()
        WHERE subject=OLD.family_id AND state IN {tasks.ACTIVE}
          AND ((kind='{tasks.DUTY}' AND payload->'key'->>1=OLD.resident_id)
            OR (kind='{tasks.NOTICE}' AND payload->>'resident_id'=OLD.resident_id));
        RETURN NULL;
        END $$""")
    c.execute("""CREATE OR REPLACE TRIGGER retire_family_member_tasks AFTER DELETE ON family_residents
                 FOR EACH ROW EXECUTE FUNCTION retire_family_member_tasks()""")


def save_policies(c, body, blocks):
    from . import roles
    from .definition import has_independent_review, find_review_duty

    for block in blocks:
        family = block["family"]
        enabled = {"summary", "queue", "recovery", "review"}
        threshold = 1
        interval = family.get("review_interval_seconds",86400)
        for role in roles.role_blocks(body, block):
            if role["role"]["key"] != "steward":
                continue
            duties = {d["duty"]["parameters"]["family_task"]: d for d in roles.duties(body, role)}
            enabled.intersection_update(duties)
            if "review" in duties:
                params = duties["review"]["duty"]["parameters"]
                if params.get("standalone_arguments"):
                    interval = params.get("family_arguments",{}).get("review_interval_seconds",interval)
            if "queue" in duties:
                args = duties["queue"]["duty"]["parameters"].get("family_arguments", {})
                threshold = args.get("queue_length_threshold", 1)
        if has_independent_review(family):
            if find_review_duty(body, block):
                enabled.add("review")
            else:
                enabled.discard("review")
        c.execute(
            """UPDATE families f SET policy_enabled=p.enabled,policy_queue_threshold=p.threshold,policy_review_seconds=p.seconds
               FROM (VALUES (%s::text[],%s::integer,%s::integer)) AS p(enabled,threshold,seconds)
               WHERE f.family_id=%s AND (f.policy_enabled,f.policy_queue_threshold,f.policy_review_seconds)
               IS DISTINCT FROM (p.enabled,p.threshold,p.seconds)""",
            (sorted(enabled), threshold, interval, block["id"]),
        )


def migrate(c):
    """Consume old cells in the install transaction. Preserve unrelated state and expiry."""
    for row in c.execute(r"""SELECT lineage_id,cells_json::jsonb AS cells_json FROM lineage_shared_state
        WHERE EXISTS (SELECT 1 FROM jsonb_object_keys(cells_json::jsonb->'cells') k
          WHERE k ~ '^family\.[^.]+\.(recovery|review|routing|dispatch_receipts)$') FOR UPDATE""").fetchall():
        state = row["cells_json"]
        removed = []
        for key, value in state["cells"].items():
            parts = key.split(".")
            if (
                len(parts) != 3
                or parts[0] != "family"
                or parts[2] not in {"recovery", "review", "routing", "dispatch_receipts"}
            ):
                continue
            fid, kind = parts[1:]
            family = c.execute(
                "SELECT family_id FROM families WHERE lineage_id=%s AND family_id=%s",
                (row["lineage_id"], fid),
            ).fetchone()
            if not family:
                continue
            if kind == "recovery":
                migrate_incidents(c, fid, value)
            elif kind == "review":
                migrate_review(c, fid, value)
            removed.append(key)
        if not removed:
            continue
        for key in removed:
            del state["cells"][key]
            state.get("expires_at", {}).pop(key, None)
        state["revision"] = state.get("revision", 0) + len(removed)
        c.execute(
            "UPDATE lineage_shared_state SET cells_json=%s WHERE lineage_id=%s",
            (json_text(state), row["lineage_id"]),
        )


def migrate_review(c, fid, ledger):
    reviewed = dict(ledger.get("reviewed") or {})
    pending = ledger.get("pending") or {}
    if pending:
        steward, mid = pending["steward"], pending["message_id"]
        receipt = c.execute(
            "SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s",
            (steward, mid),
        ).fetchone()
        if receipt:
            reviewed.update(
                (ledger.get("pending_checkpoint") or {}).get("positions") or pending.get("activity") or {}
            )
        elif pending.get("envelope", {}).get("message_id") == mid:
            # Retain the exact accepted-or-replay identity across the upgrade.
            preserved = enqueue(c, fid, steward, mid, "review", roles=["steward"],
                                frozen_notice=pending["envelope"])
            if preserved:
                reviewed.update(pending.get("activity") or {})
    for rid, position in (ledger.get("activity") or {}).items():
        if reviewed.get(rid) != position and isinstance(position, list) and len(position) == 2:
            enqueue_review(c, fid, rid, position[1], 1)


def migrate_incidents(c, fid, ledger):
    facade = c.execute(
        "SELECT resident_id FROM family_residents WHERE family_id=%s AND role='facade'", (fid,)
    ).fetchone()
    notice = ledger.get("notice") or {}
    for key, item in (ledger.get("incidents") or {}).items():
        if item.get("status") in {"completed", "cancelled", "resolved", "escalated"}:
            continue
        rid, mid = item.get("resident_id"), item.get("message_id")
        if item.get("request_message_id") and facade:
            rid, mid = facade["resident_id"], item["request_message_id"]
        attempts = int(item.get("attempts") or 0)
        source = c.execute("SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s",
                           (rid, mid)).fetchone()
        kept = source and source["state"] in {"queued", "failed"} and enqueue(
            c, fid, rid, mid, "recovery", attempts=attempts)
        if (
            kept
            and key in (notice.get("incident_keys") or [])
            and notice.get("message_id")
            and notice.get("steward")
        ):
            reserve(c, fid, rid, mid, notice["message_id"], notice["steward"], attempts,
                    ((notice.get("envelope") or {}).get("content_parts") or [{}])[0].get("text", ""))


def enqueue(c, fid, rid, mid, kind, seconds=0, *, review=False, roles=None, attempts=0, frozen_notice=None):
    key = (fid, rid, mid, kind)
    if tasks.current(c, tasks.DUTY, key, writing=True):
        return False
    if kind in {"review", "review_notice"} and c.execute(
        f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND subject=%s AND payload->'key'=%s::jsonb "
        "AND result_ref->>'status'='reviewed' AND deadline_at>now()",
        (tasks.DUTY, fid, json_text(list(key))),
    ).fetchone():
        return False
    member = c.execute("SELECT role,now() AS stamp FROM family_residents WHERE family_id=%s AND resident_id=%s FOR KEY SHARE",
                       (fid, rid)).fetchone()
    if not member or roles and member["role"] not in roles:
        return False
    now = member["stamp"]
    due = now + timedelta(seconds=seconds)
    if review:
        due = datetime.fromtimestamp((int(now.timestamp()) // seconds + 1) * seconds, timezone.utc)
    tasks.admit(c, tasks.DUTY, key, {"attempts": attempts, "frozen_notice": frozen_notice,
                "review_until": due.isoformat() if review else None},
                due=due, deadline=(due if review else now) + timedelta(days=7))
    return True


def live_notice(c, slot):
    if not slot or slot["deadline_at"] <= datetime.now(timezone.utc):
        return None
    facts = slot["payload"]
    # Historical membership removals may precede the offline task conversion.
    if c.execute("SELECT 1 FROM family_residents WHERE family_id=%s AND resident_id=%s",
                 (slot["subject"], facts["resident_id"])).fetchone():
        return facts
    return None


def reserve(c, fid, rid, mid, notice_id, steward, attempt, brief):
    task = tasks.current(c, tasks.NOTICE, [fid], writing=True)
    now = c.execute("SELECT now() AS stamp").fetchone()["stamp"]
    if task:
        previous = live_notice(c, task)
        if previous:
            if (previous["resident_id"], previous["message_id"]) != (rid, mid):
                return None
            if previous["notice_id"] == notice_id:
                brief = previous["brief"] or brief
                if previous["steward"] == steward and previous["brief"]:
                    return previous
        tasks.close(c, task)
    facts = dict(resident_id=rid, message_id=mid, notice_id=notice_id, steward=steward,
                 attempt=attempt, brief=brief)
    deadline = now + timedelta(days=7)
    tasks.admit(c, tasks.NOTICE, [fid], facts, due=deadline, deadline=deadline)
    return facts


def observe_queue(c, rid, items):
    if not items:
        return
    for row in c.execute(
        """SELECT r.family_id FROM family_residents r
        JOIN families f USING(family_id)
        WHERE r.resident_id=%s AND r.role='member' AND (f.policy_enabled IS NULL OR 'queue'=ANY(f.policy_enabled))
        AND %s>coalesce(f.policy_queue_threshold,1)""",
        (rid, len(items)),
    ).fetchall():
        enqueue(c, row["family_id"], rid, items[0]["message_id"], "queue")


def enqueue_review(c, fid, rid, mid, seconds):
    enqueue(c, fid, rid, mid, "review", seconds, review=True, roles=["member", "facade"])


def observe(c, rid, mid, state, cursor=None):
    if state == "failed" and cursor is not None:
        from ..resident.conversation_records import INPUT_STATE_CHANGED

        previous = c.execute(
            """SELECT payload_json::jsonb->'input_state'->>'state' AS state FROM conversation_events
            WHERE resident_id=%s AND event_type=%s AND subject_id=%s AND cursor<%s ORDER BY cursor DESC LIMIT 1""",
            (rid, INPUT_STATE_CHANGED, mid, cursor),
        ).fetchone()
        if previous and previous["state"] == "failed":
            return
    memberships = c.execute(
        """SELECT r.family_id,r.role,f.personal_ama_id,coalesce(f.policy_review_seconds,f.review_interval_seconds) AS review_interval_seconds,f.policy_enabled AS enabled,
               coalesce(cs.state_json::jsonb->>'intake_state','open') AS intake_state
        FROM family_residents r JOIN families f USING(family_id)
        LEFT JOIN conversation_states cs ON cs.resident_id=r.resident_id WHERE r.resident_id=%s
 AND (%s <> 'queued' OR NOT EXISTS (
            SELECT 1 FROM resident_mailbox m WHERE m.resident_id=r.resident_id
            AND m.message_id=%s AND m.place='info'))""",
        (rid, state, mid),
    ).fetchall()
    for member in memberships:
        fid = member["family_id"]
        enabled = (
            member["enabled"]
            if member["enabled"] is not None
            else ("review", "summary", "recovery", "queue")
        )
        key = (fid, rid, mid, "recovery")
        slot = tasks.current(c, tasks.NOTICE, [fid])
        notice = slot["payload"] if slot else {}
        if member["role"] == "steward" and (notice.get("steward"), notice.get("notice_id")) == (rid, mid):
            if state in {"completed", "cancelled", "failed"}:
                wake(c, (fid, notice["resident_id"], notice["message_id"], "recovery"))
            continue
        if (
            state == "queued"
            and "review" in enabled
            and member["personal_ama_id"]
            and member["role"] in {"member", "facade"}
        ):
            enqueue_review(c, fid, rid, mid, max(86400, member["review_interval_seconds"]))
        if state in {"completed", "cancelled"}:
            task = tasks.current(c, tasks.DUTY, key, writing=True)
            if task:
                tasks.close(c, task)
            release_slot(c, key)
            if state == "completed" and member["role"] == "member":
                if "review" in enabled and not member["personal_ama_id"]:
                    enqueue_review(c, fid, rid, mid, member["review_interval_seconds"])
                if "summary" in enabled:
                    enqueue(c, fid, rid, mid, "summary")
        elif state in {"queued", "failed"} and "recovery" in enabled:
            enqueue(
                c,
                fid,
                rid,
                mid,
                "recovery",
                300 if state == "queued" and member["intake_state"] == "open" else 0,
            )
            if state == "failed":
                wake(c, key, first=True)


def wake(c, key, *, first=False):
    row = tasks.current(c, tasks.DUTY, key, writing=True)
    if row and row["state"] == "queued" and (not first or not row["payload"]["attempts"]):
        c.execute(f"UPDATE {tasks.table()} SET next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                  (tasks.DUTY, row["task_id"]))


def release_slot(c, key, *, progressing=False):
    slot = tasks.current(c, tasks.NOTICE, key[:1], writing=True)
    if not slot:
        return
    n = slot["payload"]
    if (n["resident_id"], n["message_id"]) != tuple(key[1:3]):
        return
    if progressing and not c.execute("""SELECT 1 FROM conversation_input_states source,conversation_input_states review
        WHERE (source.resident_id,source.message_id)=(%s,%s) AND source.state IN ('queued','running')
        AND (review.resident_id,review.message_id)=(%s,%s) AND review.state IN ('completed','cancelled','failed')""",
        (*key[1:3], n["steward"], n["notice_id"])).fetchone():
        return
    tasks.close(c, slot)
