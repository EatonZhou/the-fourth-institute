"""One Steward assessment request per measured low-quota episode."""
import logging
import time
from uuid import uuid4

from management_portal.execution.accounts.quota import MAX_SAMPLE_AGE_SECONDS, finite_number

from .. import background_tasks as tasks
from ..resident import execution_storage, execution_work
from ..resident.account_policy import fallback_account
from . import maintenance, storage


def has_work(connection, rid, *, include_active=True):
    queued = connection.execute(
        "SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND place='queue' LIMIT 1", (rid,)
    ).fetchone()
    if queued:
        return True
    _, turn = execution_storage.read(connection, [rid], content=False).get(rid, (0, {}))
    if not execution_work.is_active(turn) or turn.get("stop_requested_at"):
        return False
    if include_active:
        return True
    return bool(connection.execute(
        "SELECT 1 FROM conversation_input_states WHERE resident_id=%s AND message_id=%s AND state='queued'",
        (rid, turn.get("user_message_id")),
    ).fetchone())


def preferred_account(settings, account, accounts, *, principal="", catalog_reader=None):
    return fallback_account(
        accounts, account["provider"], account.get("backend_route_id") or "", [],
        include_discovered=settings.get("emergency_switch_on_quota") is True,
        priority=settings.get("quota_model_order", []) if settings.get("emergency_switch_on_quota") else [],
        account_order=settings.get("quota_account_order", []),
        threshold=settings.get("quota_candidate_percent", 15),
        model=settings.get("model", ""), effort=settings.get("reasoning_effort", ""),
        tier=settings.get("service_tier", ""), principal=principal, catalog_reader=catalog_reader,
    )


def _notice_state(record, account, closed, now):
    settings = record.get("execution_settings") or {}
    steward_closed = record["family"]["role"] == "steward" and closed
    if settings.get("auto_switch_on_quota") is not True and not steward_closed:
        return None
    quota = account.get("quota_reserve") or {}
    observed = quota.get("observed_at")
    remaining = quota.get("remaining")
    if (quota.get("fresh") is not True or quota.get("complete") is not True
            or (quota.get("close_threshold") or {}).get("metric") != "percent"
            or not finite_number(remaining) or not 0 <= remaining <= 100
            or not finite_number(observed)
            or not 0 <= now - observed <= (quota.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS)
            or quota.get("valid_until") is not None and now >= quota["valid_until"]):
        return None
    return steward_closed or remaining < settings.get("quota_alert_percent", 3)


def observe(database, observations, accounts):
    """Read the page's episodes together. Only transitions require a write."""
    now = time.time()
    low, recovered = {}, set()
    for record, account, closed in observations:
        state = _notice_state(record, account, closed, now)
        if state is None:
            continue
        key = (record["family"]["family_id"], record["resident_id"], account["account_id"])
        if state:
            low[key] = (record, account, closed)
        else:
            recovered.add(key)
    if not low and not recovered:
        return

    with database.read() as c:
        rows = c.execute(
            "SELECT family_id,resident_id,account_id,notice_id FROM family_low_quota_notices "
            "JOIN unnest(%s::text[],%s::text[],%s::text[]) AS k(family_id,resident_id,account_id) "
            "USING(family_id,resident_id,account_id)",
            tuple(map(list, zip(*low, *recovered))),
        ).fetchall()
        ended = []
        for row in rows:
            key = (row["family_id"], row["resident_id"], row["account_id"])
            low.pop(key, None)
            if key in recovered:
                ended.append((*key, row["notice_id"]))
        # Check work in bulk before preparing any actual notice.
        waiting = [rid for _, rid, _ in low]
        busy = set()
        if waiting:
            busy.update(row["resident_id"] for row in c.execute(
                "SELECT DISTINCT resident_id FROM resident_mailbox WHERE resident_id=ANY(%s) AND place='queue'",
                (waiting,)).fetchall())
            turns = execution_storage.read(c, set(waiting) - busy, content=False)
            busy.update(rid for rid, (_, turn) in turns.items()
                        if execution_work.is_active(turn) and not turn.get("stop_requested_at"))

    if ended:
        # A concurrent recovery and new low must not lose the new episode.
        database.write(lambda c: c.execute(
            "DELETE FROM family_low_quota_notices n "
            "USING unnest(%s::text[],%s::text[],%s::text[],%s::text[]) AS e(f,r,a,id) "
            "WHERE (n.family_id,n.resident_id,n.account_id,n.notice_id)=(e.f,e.r,e.a,e.id)",
            tuple(map(list, zip(*ended)))))
    for key, (record, account, closed) in low.items():
        if key[1] in busy:
            try:
                _begin_episode(database, key, record, account, accounts, closed)
            except Exception:
                logging.getLogger(__name__).exception("Quota notice failed for %s", key[1])


def _begin_episode(database, key, record, account, accounts, closed):
    family_id, rid, aid = key
    settings = record.get("execution_settings") or {}
    steward = record["family"]["role"] == "steward"
    automatic = settings.get("auto_switch_on_quota") is True
    remaining = account["quota_reserve"]["remaining"]
    threshold = settings.get("quota_alert_percent", 3)

    def prepare(c):
        if not _notice_state(record, account, closed, time.time()) or not has_work(c, rid):
            return
        roles = storage.roles_of(c, family_id)
        if not roles["facade"] or not roles["steward"]:
            return None
        target = preferred_account(settings, account, accounts, principal=rid)
        if target:
            model = (target.get("migration_model") or settings.get("model")
                     or account["selection_catalog"]["default_model"])
            assessment = (f"本次观测的首选候选为账号 {target['account_id']}，模型 {model}。"
                          "请评估是否换号，也可以继续使用当前账号。")
        else:
            assessment = "本次观测没有符合该成员切换策略的候选，请保留原绑定。"
        brief = (f"成员 {rid} 当前账号 {aid} 剩余额度为 {remaining:g}%，低于设置的 {threshold:g}%。"
                 f"{assessment}")
        row = c.execute(
            "INSERT INTO family_low_quota_notices(family_id,resident_id,account_id,notice_id,brief) "
            "VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING notice_id,brief",
            (*key, "msg_" + uuid4().hex, brief)).fetchone()
        if row:
            if steward and closed and automatic:
                return
            tasks.store.enqueue(c, kind=tasks.LOW_QUOTA, task_id=row["notice_id"], subject=rid,
                                payload={"family_id": family_id, "resident_id": rid, "account_id": aid,
                                         "contact": steward and closed, "brief": brief})

    database.write(prepare)


def deliver(identifier, payload):
    from ..state_store import get_lineage_data_store
    from ..resident.record_domain import find_resident
    from .owners import recovery_recipients

    database = get_lineage_data_store().database
    with database.read() as c:
        row = c.execute("SELECT 1 FROM family_low_quota_notices WHERE family_id=%s AND resident_id=%s "
                        "AND account_id=%s AND notice_id=%s",
                        (payload["family_id"], payload["resident_id"], payload["account_id"], identifier)).fetchone()
        if not row:
            return
        roles = storage.roles_of(c, payload["family_id"])
    if not roles["facade"] or not roles["steward"]:
        return
    facade = roles["facade"][0]
    if payload["contact"] and roles["steward"][0] == payload["resident_id"]:
        record = find_resident(facade)
        contacts = recovery_recipients(record, None)
        if contacts:
            maintenance.create_notification(record["lineage_id"], title="Family steward 额度不足",
                                            message=payload["brief"], recipients=contacts, severity="error",
                                            created_by=facade, notification_id=identifier)
    elif delivery_key := payload.get("delivery_key"):
        maintenance.deliver_resident_message(actor=facade, identity={"resident_id": roles["steward"][0]},
                business_ref="duty/low-quota-assessment",
                message=maintenance.envelope(identifier, payload["brief"]), idempotency_key=delivery_key)
    else:
        maintenance.send({"facade": facade}, roles["steward"][0], "low-quota-assessment",
                         maintenance.envelope(identifier, payload["brief"]))
