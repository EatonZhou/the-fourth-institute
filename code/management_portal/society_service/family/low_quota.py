"""One Steward assessment request per measured low-quota episode."""
import time
from uuid import uuid4

from management_portal.execution.accounts.quota import MAX_SAMPLE_AGE_SECONDS, finite_number

from ..resident import execution_storage, execution_work
from ..resident.account_policy import fallback_account
from . import maintenance, storage


def has_work(connection, rid):
    queued = connection.execute(
        "SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND place='queue' LIMIT 1", (rid,)
    ).fetchone()
    if queued:
        return True
    _, turn = execution_storage.read(connection, [rid], content=False).get(rid, (0, {}))
    return execution_work.is_active(turn) and not turn.get("stop_requested_at")


def preferred_account(settings, account, accounts):
    return fallback_account(
        accounts, account["provider"], account.get("backend_route_id") or "", [],
        include_discovered=settings.get("emergency_switch_on_quota") is True,
        priority=settings.get("quota_model_order", []) if settings.get("emergency_switch_on_quota") else [],
        account_order=settings.get("quota_account_order", []),
        threshold=settings.get("quota_candidate_percent", 15),
        model=settings.get("model", ""), effort=settings.get("reasoning_effort", ""),
    )


def observe(database, record, account, accounts):
    settings = record.get("execution_settings") or {}
    if settings.get("auto_switch_on_quota") is not True:
        return
    quota = account.get("quota_reserve") or {}
    observed = quota.get("observed_at")
    remaining = quota.get("remaining")
    now = time.time()
    if (quota.get("fresh") is not True or quota.get("complete") is not True
            or (quota.get("close_threshold") or {}).get("metric") != "percent"
            or not finite_number(remaining) or not 0 <= remaining <= 100
            or not finite_number(observed)
            or not 0 <= now - observed <= (quota.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS)
            or quota.get("valid_until") is not None and now >= quota["valid_until"]):
        return

    threshold = settings.get("quota_alert_percent", 3)
    rid = record["resident_id"]
    aid = account["account_id"]
    family_id = record["family"]["family_id"]
    key = (family_id, rid, aid)
    if remaining >= threshold:
        database.write(lambda c: c.execute(
            "DELETE FROM family_low_quota_notices WHERE family_id=%s AND resident_id=%s AND account_id=%s", key))
        return

    def prepare(c):
        row = c.execute(
            "SELECT notice_id,brief,delivered FROM family_low_quota_notices "
            "WHERE family_id=%s AND resident_id=%s AND account_id=%s", key).fetchone()
        if row and row["delivered"]:
            return None
        if not has_work(c, rid):
            return None
        roles = storage.roles_of(c, family_id)
        if not roles["facade"] or not roles["steward"]:
            return None
        if not row:
            target = preferred_account(settings, account, accounts)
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
            return roles["facade"][0], roles["steward"][0], row

    pending = database.write(prepare)
    if pending:
        facade, steward, row = pending
        identifier = row["notice_id"]
        maintenance.send({"facade": facade}, steward, "low-quota-assessment",
                         maintenance.envelope(identifier, row["brief"]))
        database.write(lambda c: c.execute(
            "UPDATE family_low_quota_notices SET delivered=true WHERE family_id=%s AND resident_id=%s "
            "AND account_id=%s AND notice_id=%s", (*key, identifier)))
