"""Durable Family duties. Each deadline belongs to one input and disappears with it."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4
from management_common.json_columns import json_text

KEY_FIELDS = ("family_id", "resident_id", "message_id", "kind")
KEY = "family_id=%s AND resident_id=%s AND message_id=%s AND kind=%s"


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS family_input_duties (
        family_id text NOT NULL, resident_id text NOT NULL, message_id text NOT NULL,
        kind text NOT NULL, status text NOT NULL DEFAULT 'open', attempts integer NOT NULL DEFAULT 0,
        review_until timestamptz, due_at timestamptz, expires_at timestamptz NOT NULL DEFAULT now()+interval '7 days',
        frozen_notice jsonb, lease text NOT NULL DEFAULT '',
        PRIMARY KEY(family_id,resident_id,message_id,kind),
        FOREIGN KEY(family_id,resident_id) REFERENCES family_residents ON DELETE CASCADE)""")
    c.execute(
        "CREATE INDEX IF NOT EXISTS family_duties_due ON family_input_duties(due_at) WHERE due_at IS NOT NULL"
    )
    c.execute("CREATE INDEX IF NOT EXISTS family_duties_expiry ON family_input_duties(expires_at)")
    c.execute("""CREATE TABLE IF NOT EXISTS family_recovery_notices (
        family_id text PRIMARY KEY REFERENCES families ON DELETE CASCADE,
        resident_id text NOT NULL, message_id text NOT NULL, notice_id text NOT NULL,
        steward text NOT NULL, attempt integer NOT NULL, expires_at timestamptz NOT NULL, brief text NOT NULL DEFAULT '',
        FOREIGN KEY(family_id,resident_id) REFERENCES family_residents ON DELETE CASCADE)""")
    c.execute("""CREATE TABLE IF NOT EXISTS family_maintenance_policy (
        family_id text PRIMARY KEY REFERENCES families ON DELETE CASCADE,
        enabled text[] NOT NULL, queue_threshold integer NOT NULL, review_seconds integer NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS family_low_quota_notices (
        family_id text NOT NULL, resident_id text NOT NULL, account_id text NOT NULL,
        notice_id text NOT NULL, brief text NOT NULL, delivered boolean NOT NULL DEFAULT false,
        PRIMARY KEY(family_id,resident_id,account_id),
        FOREIGN KEY(family_id,resident_id) REFERENCES family_residents ON DELETE CASCADE)""")
    migrate(c)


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
            """INSERT INTO family_maintenance_policy(family_id,enabled,queue_threshold,review_seconds) VALUES (%s,%s,%s,%s)
            ON CONFLICT(family_id) DO UPDATE SET enabled=excluded.enabled,queue_threshold=excluded.queue_threshold,review_seconds=excluded.review_seconds
            WHERE (family_maintenance_policy.enabled,family_maintenance_policy.queue_threshold,family_maintenance_policy.review_seconds)
                IS DISTINCT FROM (excluded.enabled,excluded.queue_threshold,excluded.review_seconds)""",
            (block["id"], sorted(enabled), threshold, interval),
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
            preserved = c.execute(
                """INSERT INTO family_input_duties(family_id,resident_id,message_id,kind,due_at,frozen_notice)
                SELECT family_id,resident_id,%s,'review',now(),%s FROM family_residents
                WHERE family_id=%s AND role='steward' AND resident_id=%s
                ON CONFLICT DO NOTHING RETURNING resident_id""",
                (mid, json_text(pending["envelope"]), fid, steward),
            ).fetchone()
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
        kept = c.execute(
            """INSERT INTO family_input_duties(family_id,resident_id,message_id,kind,attempts,due_at)
            SELECT r.family_id,r.resident_id,s.message_id,'recovery',%s,now()
            FROM family_residents r JOIN conversation_input_states s USING(resident_id)
            WHERE r.family_id=%s AND r.resident_id=%s AND s.message_id=%s AND s.state IN ('queued','failed')
            ON CONFLICT DO NOTHING RETURNING family_id""",
            (attempts, fid, rid, mid),
        ).fetchone()
        if (
            kept
            and key in (notice.get("incident_keys") or [])
            and notice.get("message_id")
            and notice.get("steward")
        ):
            c.execute(
                """INSERT INTO family_recovery_notices(family_id,resident_id,message_id,notice_id,steward,attempt,expires_at,brief) VALUES (%s,%s,%s,%s,%s,%s,now()+interval '7 days',%s)
                ON CONFLICT DO NOTHING""",
                (
                    fid,
                    rid,
                    mid,
                    notice["message_id"],
                    notice["steward"],
                    attempts,
                    ((notice.get("envelope") or {}).get("content_parts") or [{}])[0].get("text", ""),
                ),
            )


def enqueue(c, fid, rid, mid, kind, seconds=0):
    c.execute(
        """INSERT INTO family_input_duties(family_id,resident_id,message_id,kind,due_at)
        SELECT family_id,resident_id,%s,%s,now()+%s FROM family_residents WHERE family_id=%s AND resident_id=%s
        ON CONFLICT DO NOTHING""",
        (mid, kind, timedelta(seconds=seconds), fid, rid),
    )


def observe_queue(c, rid, items):
    if not items:
        return
    for row in c.execute(
        """SELECT r.family_id FROM family_residents r
        LEFT JOIN family_maintenance_policy p USING(family_id)
        WHERE r.resident_id=%s AND r.role='member' AND (p.enabled IS NULL OR 'queue'=ANY(p.enabled))
        AND %s>coalesce(p.queue_threshold,1)""",
        (rid, len(items)),
    ).fetchall():
        enqueue(c, row["family_id"], rid, items[0]["message_id"], "queue")


def enqueue_review(c, fid, rid, mid, seconds):
    # Every activity keeps its own expiry. One interval names one Steward input,
    # even if a worker crashes after delivery or more completions follow.
    c.execute(
        """WITH slot AS (SELECT to_timestamp(
        (floor(extract(epoch FROM now())/%s)+1)*%s) AS deadline)
        INSERT INTO family_input_duties(family_id,resident_id,message_id,kind,review_until,due_at,expires_at)
        SELECT family_id,resident_id,%s,'review',deadline,deadline,deadline+interval '7 days'
        FROM family_residents,slot WHERE family_id=%s AND resident_id=%s AND role IN ('member','facade')
        ON CONFLICT DO NOTHING""",
        (seconds, seconds, mid, fid, rid),
    )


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
        """SELECT r.family_id,r.role,f.personal_ama_id,coalesce(p.review_seconds,f.review_interval_seconds) AS review_interval_seconds,p.enabled,
               coalesce(cs.state_json::jsonb->>'intake_state','open') AS intake_state
        FROM family_residents r JOIN families f USING(family_id) LEFT JOIN family_maintenance_policy p USING(family_id)
        LEFT JOIN conversation_states cs ON cs.resident_id=r.resident_id WHERE r.resident_id=%s
        AND f.deleted_at IS NULL AND (%s <> 'queued' OR NOT EXISTS (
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
        if (
            member["role"] == "steward"
            and c.execute(
                """SELECT 1 FROM family_recovery_notices
                WHERE family_id=%s AND steward=%s AND notice_id=%s""",
                key[:3],
            ).fetchone()
        ):
            if state in {"completed", "cancelled", "failed"}:
                c.execute(
                    """UPDATE family_input_duties d SET due_at=now() FROM family_recovery_notices n
                    WHERE n.family_id=%s AND n.steward=%s AND n.notice_id=%s AND
                    (d.family_id,d.resident_id,d.message_id)=(n.family_id,n.resident_id,n.message_id)
                    AND d.kind='recovery' AND d.lease=''""",
                    key[:3],
                )
            continue
        if (
            state == "queued"
            and "review" in enabled
            and member["personal_ama_id"]
            and member["role"] in {"member", "facade"}
        ):
            enqueue_review(c, fid, rid, mid, max(86400, member["review_interval_seconds"]))
        if state in {"completed", "cancelled"}:
            c.execute(f"DELETE FROM family_input_duties WHERE {KEY}", key)
            c.execute(
                "DELETE FROM family_recovery_notices WHERE family_id=%s AND resident_id=%s AND message_id=%s",
                key[:3],
            )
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
                c.execute(
                    f"UPDATE family_input_duties SET due_at=now() WHERE {KEY} AND lease='' AND attempts=0",
                    key,
                )


def claim(c):
    token = uuid4().hex
    return c.execute(
        """WITH next AS (
        SELECT family_id,resident_id,message_id,kind FROM family_input_duties
        WHERE due_at<=now() AND expires_at>now() ORDER BY due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        UPDATE family_input_duties d SET lease=%s,due_at=now()+interval '5 minutes' FROM next
        WHERE (d.family_id,d.resident_id,d.message_id,d.kind)=(next.family_id,next.resident_id,next.message_id,next.kind)
        RETURNING d.family_id,d.resident_id,d.message_id,d.kind,d.attempts,d.lease,d.review_until,d.frozen_notice""",
        (token,),
    ).fetchone()


def finish(c, item, status):
    key = (*(item[k] for k in KEY_FIELDS), item["lease"])
    where = KEY + " AND lease=%s"
    if status == "closed":
        if c.execute(f"DELETE FROM family_input_duties WHERE {where} RETURNING family_id", key).fetchone():
            if item["kind"] == "recovery":
                c.execute(
                    "DELETE FROM family_recovery_notices WHERE family_id=%s AND resident_id=%s AND message_id=%s",
                    key[:3],
                )
    elif status == "reviewed":
        c.execute(
            f"UPDATE family_input_duties SET status='reviewed',due_at=NULL,lease='' WHERE {where}", key
        )
    else:
        updated = c.execute(
            f"""UPDATE family_input_duties d SET attempts=CASE WHEN %s THEN greatest(attempts,
                      coalesce((SELECT n.attempt FROM family_recovery_notices n
                                WHERE (n.family_id,n.resident_id,n.message_id)=(d.family_id,d.resident_id,d.message_id)),attempts))
                      ELSE attempts END,due_at=now()+interval '5 minutes',
                      lease='' WHERE {where} RETURNING family_id""",
            (status in {"requested", "progressing"}, *key),
        ).fetchone()
        if updated and status == "progressing":
            # Keep watching the original input, but free the Family-wide slot
            # once the Steward has finished and the input can proceed.
            c.execute(
                """DELETE FROM family_recovery_notices n USING conversation_input_states source,
                    conversation_input_states review
                WHERE (n.family_id,n.resident_id,n.message_id)=(%s,%s,%s)
                  AND (source.resident_id,source.message_id)=(n.resident_id,n.message_id)
                  AND source.state IN ('queued','running')
                  AND (review.resident_id,review.message_id)=(n.steward,n.notice_id)
                  AND review.state IN ('completed','failed','cancelled')""",
                key[:3],
            )


def expire(c):
    c.execute("DELETE FROM family_recovery_notices WHERE expires_at<=now()")
    c.execute("DELETE FROM family_input_duties WHERE expires_at<=now()")
