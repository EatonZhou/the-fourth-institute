"""Durable Family duties. Each deadline belongs to one input and disappears with it."""

from __future__ import annotations
from management_common.clock import utc_now

from datetime import datetime, timedelta, timezone
from .. import background_tasks as tasks
from management_common.json_columns import json_text

KEY_FIELDS = ("family_id", "resident_id", "message_id", "kind")


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS family_low_quota_notices (
        family_id text NOT NULL, resident_id text NOT NULL, account_id text NOT NULL,
        notice_id text NOT NULL, brief text NOT NULL,
        PRIMARY KEY(family_id,resident_id,account_id),
        FOREIGN KEY(family_id,resident_id) REFERENCES family_residents ON DELETE CASCADE)""")
    install_membership_cleanup(c)


def install_membership_cleanup(c):
    """Rows formerly removed by the membership FK terminate in the removal transaction."""
    c.execute(f"""CREATE OR REPLACE FUNCTION retire_family_member_tasks() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        PERFORM {tasks.store.schema()}.cancel_active_task(kind,task_id) FROM {tasks.table()}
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


def enqueue(c, fid, rid, mid, kind, seconds=0, *, review=False, roles=None, frozen_notice=None):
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
    tasks.admit(c, tasks.DUTY, key, {"frozen_notice": frozen_notice,
                "review_until": due.isoformat() if review else None},
                due=due, deadline=(due if review else now) + timedelta(days=7))
    return True


def live_notice(slot):
    if not slot or slot["deadline_at"] <= utc_now():
        return None
    return slot["payload"]


def reserve(c, fid, rid, mid, notice_id, steward, attempt, brief):
    # Membership removal terminates its notices in the same transaction.
    if not c.execute("SELECT 1 FROM family_residents WHERE family_id=%s AND resident_id=%s FOR KEY SHARE",
                     (fid, rid)).fetchone():
        return None
    task = tasks.current(c, tasks.NOTICE, [fid], writing=True)
    now = c.execute("SELECT now() AS stamp").fetchone()["stamp"]
    if task:
        previous = live_notice(task)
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


# Admission joins these facts to its newly allocated cursor. Other
# transitions use the same policy projection against the current stream.
INPUT_MEMBERSHIPS = """
    SELECT r.resident_id, r.family_id, r.role, f.personal_ama_id,
           coalesce(f.policy_review_seconds, f.review_interval_seconds) AS review_interval_seconds,
           f.policy_enabled AS enabled
    FROM family_residents r JOIN families f USING (family_id)
"""


def observe(c, rid, mid, state, cursor=None, *, memberships=None):
    if state == "running":
        return
    if state == "failed" and cursor is not None:
        from ..resident.conversation_records import INPUT_STATE_CHANGED

        previous = c.execute(
            """SELECT payload_json::jsonb->'input_state'->>'state' AS state FROM conversation_events
            WHERE resident_id=%s AND event_type=%s AND subject_id=%s AND cursor<%s ORDER BY cursor DESC LIMIT 1""",
            (rid, INPUT_STATE_CHANGED, mid, cursor),
        ).fetchone()
        if previous and previous["state"] == "failed":
            return
    if memberships is None:
        memberships = c.execute(f"""
            SELECT r.*, coalesce(cs.state_json->>'intake_state', 'open') AS intake_state
            FROM ({INPUT_MEMBERSHIPS}) r
            LEFT JOIN conversation_states cs USING (resident_id)
            WHERE r.resident_id=%s AND (%s <> 'queued' OR NOT EXISTS (
                SELECT 1 FROM resident_mailbox m WHERE m.resident_id=r.resident_id
                  AND m.message_id=%s AND m.place='info'))
        """, (rid, state, mid)).fetchall()
    for member in memberships:
        fid = member["family_id"]
        enabled = (
            member["enabled"]
            if member["enabled"] is not None
            else ("review", "summary", "recovery", "queue")
        )
        key = (fid, rid, mid, "recovery")
        if member["role"] == "steward":
            slot = tasks.current(c, tasks.NOTICE, [fid])
            notice = slot["payload"] if slot else {}
            if (notice.get("steward"), notice.get("notice_id")) == (rid, mid):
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
    if row and row["state"] == "queued" and (not first or not row["progress"].get("recovery_notices")):
        tasks.store.record(c, tasks.DUTY, row["task_id"], values={"next_attempt_at": tasks.store.NOW}, touch=False)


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
