"""Apply measured account thresholds to the durable Resident intake switch."""
import logging
import time

from management_portal.execution.accounts.quota import MAX_SAMPLE_AGE_SECONDS, finite_number

from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable

from .family import facade as family_facade; from .resident import backend as resident_backend, catalog as resident_catalog, input_queue_domain as resident_input_queue_domain
from .resident import record_domain as resident_record_domain, session_credits as resident_session_credits
from .family import low_quota
from .domain_ports import execution_port
from .lifecycle import wake_execution_binding
from .resident.intake_reason import should_switch_closed_account
from .resident.quota_account_routes import _resident_quota_account_resolver


def _observed_intake(account, now):
    if not account:
        return "open"  # No observation can sustain our automatic Close.
    quota = account.get("quota_reserve") or {}
    threshold = quota.get("close_threshold") or {}
    if quota.get("credits_active") is True:
        return "open"
    if quota.get("used_up") is True:
        return "closed"
    if (account.get("status") not in {"ok", "available"}
            or quota.get("fresh") is not True or quota.get("complete") is not True
            or quota.get("status") not in {"available", "reserved"}
            or not threshold.get("supported") or not finite_number(threshold.get("value"))
            or not finite_number(quota.get("remaining"))):
        return "open"  # An unconfirmed reading can only release our own Close.
    observed = quota.get("observed_at")
    if (not finite_number(observed) or not 0 <= now - observed <= (quota.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS)
            or quota.get("valid_until") is not None and now >= quota["valid_until"]):
        return "open"
    return "closed" if quota["remaining"] < threshold["value"] else "open"


def _needs_change(record, target):
    if str(record.get("intake_transition_id") or "").startswith("quota:rejected:"):
        return False
    if record.get("intake_open") is False:
        return target == "open" and str(record.get("intake_transition_id") or "").startswith("quota:")
    return target == "closed"


PAGE_SIZE = 128


def _candidate_page(catalog, low, after):
    # A bound Session takes precedence over the configured account. Ask its
    # owner for the reverse lookup even when the configured route differs.
    routes = {(a["provider"], a["backend_route_id"]) for a in low}
    bound = execution_port.sessions().resident_bindings_on_routes(routes, after=after, limit=PAGE_SIZE) if routes else []
    providers = [a["provider"] for a in low]
    route_ids = [a["backend_route_id"] for a in low]
    with catalog.state_store.database.read() as connection:
        configured = connection.execute(
            "SELECT r.resident_id FROM residents r "
            "WHERE r.registration_state='ready' AND r.resident_id > %s AND ("
            "(r.execution_settings_json->'auto_switch_on_quota' = 'true'::jsonb AND EXISTS "
            "(SELECT 1 FROM family_residents m WHERE m.resident_id=r.resident_id AND m.role<>'facade')) OR "
            "r.intake_transition_id LIKE 'quota:%%' OR (r.intake_open AND EXISTS ("
            "SELECT 1 FROM unnest(%s::text[],%s::text[]) AS target(provider,route_id) "
            "WHERE (r.backend=target.provider AND "
            "(COALESCE(r.backend_route_id,'')='' OR r.backend_route_id=target.route_id)) "
            "OR (r.backend='provider_api' AND r.backend_route_id=target.provider)))) "
            "ORDER BY r.resident_id LIMIT %s", (after, providers, route_ids, PAGE_SIZE),
        ).fetchall()
    return sorted(set(bound).union(row["resident_id"] for row in configured))[:PAGE_SIZE]


class QuotaIntakeObserver:
    def watch(self, stop, owns):
        """Resample after subscription, takeover and relevant committed changes."""
        from management_common.portal.database import _database_schema
        from management_common.state.notifications import CHANNEL, subscribe
        from psycopg import OperationalError
        database = resident_catalog.get_catalog().state_store.database
        watched = {(_database_schema(schema), domain) for schema, domain in (
            ("execution_accounts", "account_catalog"), ("model_apis", "account_catalog"),
            ("execution_accounts", "account_status"), ("execution_account_observations", "account_quota"),
            ("execution_runtime", "account_quota"), ("agent", "chat_route"))}
        while not stop.is_set():
            try:
                with subscribe(database.dsn, CHANNEL) as subscription:
                    pending = True
                    changed_residents = set()
                    while not stop.is_set():
                        if not owns():
                            pending = True
                        elif pending:
                            changed_residents.clear()
                            after = reconcile_quota_intake()
                            while after and owns() and not stop.is_set():
                                after = reconcile_quota_intake(after)
                            pending = bool(after)
                        elif changed_residents:
                            reconcile_quota_intake(resident_ids=sorted(changed_residents))
                            changed_residents.clear()
                        for event in subscription.notifies(timeout=1, stop_after=1024):
                            parts = event.payload.split(":", 2)
                            if len(parts) != 3:
                                continue
                            if tuple(parts[:2]) in watched:
                                pending = True
                            elif parts[:2] == [database.schema, "resident"]:
                                key = parts[2].split(":", 1)[0]
                                if key == "*":
                                    pending = True
                                elif key:
                                    changed_residents.add(key)
            except (OperationalError, OSError, RuntimeError, ValueError):
                logging.getLogger(__name__).exception("Quota subscription interrupted")
                stop.wait(1)


def reconcile_quota_intake(after="", *, resident_ids=None):
    """Reconcile a keyset page from the current quota measurements and bindings."""
    try:
        accounts = execution_port.service().accounts()["accounts"]
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown, TimeoutError) as error:
        logging.getLogger(__name__).warning("Account observations unavailable: %s", type(error).__name__)
        accounts = []
    by_id = {account["account_id"]: account for account in accounts}
    providers = {account["provider"] for account in accounts}
    resolver = _resident_quota_account_resolver(accounts)

    def resolve(record, binding):
        if resident_backend.execution_provider(record) in providers:
            return resolver(record, binding)
        return ""

    now = time.time()
    low = [a for a in accounts if _observed_intake(a, now) == "closed"]
    catalog = resident_catalog.get_catalog()
    ids = _candidate_page(catalog, low, after) if resident_ids is None else resident_ids
    # A quota notification can arrive before the display projection invalidates.
    # Admission decisions use committed settings for the entire page.
    with catalog.state_store.database.snapshot():
        records = catalog.get_identity_records(ids)
    bindings = resident_backend.session_routes_for_bindings(
        resident_backend.execution_binding_id(r) for r in records)
    with family_facade.membership_projection(r["resident_id"] for r in records):
        for record in records:
            if not resident_catalog.registration_ready(record) or family_facade.is_facade(record):
                continue
            binding = bindings.get(resident_backend.execution_binding_id(record), {})
            account_id = resolve(record, binding)
            account = by_id.get(account_id, {})
            target = _observed_intake(account, time.time())
            released = (target == "closed" and not (account.get("quota_reserve") or {}).get("used_up")
                        and resident_session_credits.override_enabled(record))
            if released:
                target = "open"
            if record.get("family"):
                try:
                    low_quota.observe(catalog.state_store.database, record, account, accounts, closed=target == "closed")
                except Exception:
                    logging.getLogger(__name__).exception("Quota notice failed for %s", record["resident_id"])
            if str(record.get("intake_transition_id") or "").startswith("quota:rejected:"):
                from .resident.quota_rejection import wake_on_observation
                wake_on_observation(catalog.state_store.database, record)
                continue
            if _needs_change(record, target):
                if _apply(record, target, account_id, account, resolve, binding, released=released):
                    record = catalog.get_admission(record["resident_id"])
            if target == "closed" and should_switch_closed_account(record):
                try:
                    _migrate_closed(catalog, record, record["execution_settings"], account, accounts)
                except Exception:
                    logging.getLogger(__name__).exception("Quota close migration deferred for %s", record["resident_id"])
    return ids[-1] if len(ids) == PAGE_SIZE else ""


def _migrate_closed(catalog, record, settings, account, accounts):
    from .resident import account_policy, quota_rejection, restart_domain

    rid = record["resident_id"]
    candidate = low_quota.preferred_account(settings, account, accounts, principal=rid)
    if not candidate:
        return False
    transition = record["intake_transition_id"]
    options = account_policy.migration_target_options(candidate, account["provider"],
        source_settings=settings, source_account=account)
    with resident_record_domain.state_lock(rid):
        current = resident_record_domain.find_resident_for_admission(rid)
        if (not current or current.get("intake_open") is not False
                or current.get("intake_transition_id") != transition
                or current.get("execution_settings") != settings
                or current.get("backend_route_id") != record.get("backend_route_id")):
            return False
        # New Provider rejections already wait in the queue. Older failures
        # retain their checkpoint and may now join the same migration.
        failed = quota_rejection.failed_checkpoints(current)
        if failed:
            quota_rejection.queue_failed_inputs(current, failed)
        with catalog.state_store.database.read() as connection:
            if (current.get("family") or {}).get("role") != "steward" and not low_quota.has_work(
                    connection, rid, include_active=settings.get("switch_on_quota_close") is True):
                return False
    receipt = restart_domain.restart_resident_session(rid, rid, {
        **options, "operation": "switch_account", "idempotency_key": "switch:" + transition,
    }, portal_reason="quota_switch", intake_transition_id=transition)
    return bool(receipt) and receipt.get("status") not in {"failed", "cancelled", "superseded"}


def recheck_quota_closed_intake(record, *, account_switched=False):
    """Let waiting work recheck an automatic close without waiting for a catalog sweep."""
    try:
        if account_switched and str(record.get("intake_transition_id") or "").startswith("quota:rejected:"):
            from .resident.quota_rejection import recheck_after_switch
            return recheck_after_switch(record)
        if not _needs_change(record, "open"):
            return
        accounts = execution_port.service().accounts()["accounts"]
        binding = resident_backend.session_record(record)
        resolve = _resident_quota_account_resolver(accounts)
        account_id = resolve(record, binding)
        account = next((item for item in accounts if item["account_id"] == account_id), None)
        if account and _observed_intake(account, time.time()) == "open":
            return _apply(record, "open", account_id, account, resolve, binding, released=False)
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown, TimeoutError, ValueError) as error:
        # Keep accepting the input into its queue; the observer retries independently.
        logging.getLogger(__name__).warning("Quota recheck deferred for %s: %s",
                                            record["resident_id"], type(error).__name__)


def _apply(snapshot, target, account_id, account, resolve, binding, *, released):
    rid = snapshot["resident_id"]
    with resident_record_domain.state_lock(rid):
        current = resident_record_domain.find_resident_canonical(rid)
        if (not current or not _needs_change(current, target)
                or current.get("intake_transition_id") != snapshot.get("intake_transition_id")
                or current.get("quota_reserve_override") != snapshot.get("quota_reserve_override")
                or resident_record_domain.lifecycle_operations().pending(rid)
                or not released and _observed_intake(account, time.time()) != target):
            return
        current_binding = resident_backend.session_record(current)
        if (current_binding.get("provider_session_ref") != binding.get("provider_session_ref")
                or resolve(current, current_binding) != account_id):
            return
        with resident_catalog.get_catalog().state_store.database.transaction():
            resident_input_queue_domain.commit_resident_intake_state(current, target, quota_close=target == "closed")
    if target == "open":
        wake_execution_binding(rid)
    return True
