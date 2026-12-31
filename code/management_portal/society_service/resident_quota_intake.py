"""Apply measured account thresholds to the durable Resident intake switch."""
import logging
import time

from management_portal.execution.accounts.quota import threshold_release_applies
from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable

from .family import facade as family_facade, low_quota
from .resident import backend as resident_backend, catalog as resident_catalog, input_queue_domain as resident_input_queue_domain
from .resident import record_domain as resident_record_domain, session_credits as resident_session_credits
from .domain_ports import execution_port
from .lifecycle import wake_execution_binding
from .resident.intake_reason import should_switch_closed_account
from .resident.default_backend import has_session_binding
from .resident.quota_account_routes import _resident_quota_account_resolver
from .resident.quota_observation import observation_deadline, observed_intake


def _needs_change(record, target):
    if str(record.get("intake_transition_id") or "").startswith("quota:rejected:"):
        return False
    if record.get("intake_open") is False:
        return target == "open" and str(record.get("intake_transition_id") or "").startswith("quota:")
    return target == "closed"


PAGE_SIZE = 128


def _accounts():
    try:
        return execution_port.service().accounts()["accounts"]
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown, TimeoutError) as error:
        logging.getLogger(__name__).warning("Account observations unavailable: %s", type(error).__name__)
        return []


def _facts(accounts, now):
    # Dispatch counts and monitor progress are unrelated to quota transitions.
    return {a["account_id"]: (
        observed_intake(a, now), (a.get("quota_reserve") or {}).get("used_up"),
        a["provider"], a["backend_route_id"], a.get("quota_reserve"), a.get("status"),
        a.get("enabled"), a.get("login_state"), a.get("selection_catalog"), a.get("rate_limits"),
    ) for a in accounts}


def _candidate_pages(catalog, facts, previous, after, exclude):
    # Only a newly applicable Close can affect ordinary open Residents. A
    # change in a fallback account can also unblock an existing migration.
    changed = {aid for aid in facts if previous is None or previous.get(aid) != facts[aid]}
    if previous is not None and not changed and previous.keys() == facts.keys():
        return
    low = {(facts[aid][2], facts[aid][3]) for aid in changed
           if facts[aid][0] == "closed" and
           (previous is None or previous.get(aid, ())[:4] != facts[aid][:4])}
    providers = sorted({provider for provider, _ in low})
    sources = {(facts[aid][2], facts[aid][3]) for aid in changed}
    source_providers = sorted({provider for provider, _ in sources})
    ids, bindings = [], {}
    while True:
        # Start from live identities, never from historical Provider sessions.
        # The actual binding may override a different configured route.
        with catalog.state_store.database.read() as connection:
            rows = connection.execute(
                "SELECT r.resident_id, r.backend, r.backend_route_id, "
                "r.intake_transition_id LIKE 'quota:%%' AS quota_closed, "
                "r.automatic, r.reopened, r.auto_select FROM (SELECT resident_id,backend,backend_route_id,intake_open,intake_transition_id, "
                "execution_settings_json->>'account_selection' = 'auto' AND "
                "execution_settings_json->'auto_switch_on_quota' = 'true'::jsonb AS auto_select, "
                "quota_reserve_override_json ? 'threshold_scope' AS reopened, "
                "execution_settings_json->'auto_switch_on_quota' = 'true'::jsonb AND EXISTS "
                "(SELECT 1 FROM family_residents m WHERE m.resident_id=s.resident_id AND m.role<>'facade') AS automatic "
                "FROM residents s WHERE registration_state='ready' AND resident_id > %s) r WHERE ("
                "r.intake_transition_id LIKE 'quota:%%' OR r.reopened OR "
                "(r.intake_open AND (r.backend=ANY(%s) OR (r.backend='provider_api' AND r.backend_route_id=ANY(%s)))) OR "
                "(r.automatic AND (r.backend=ANY(%s) OR (r.backend='provider_api' AND r.backend_route_id=ANY(%s))))) "
                "ORDER BY r.resident_id LIMIT %s",
                (after, providers, providers, source_providers, source_providers, PAGE_SIZE),
            ).fetchall()
        if not rows:
            break
        rows = [dict(row) for row in rows]
        after = rows[-1]["resident_id"]
        batch = resident_backend.session_routes_for_bindings(
            resident_backend.execution_binding_id(row) for row in rows if row["resident_id"] not in exclude)
        for row in rows:
            rid = row["resident_id"]
            if rid in exclude:
                continue
            key = resident_backend.execution_binding_id(row)
            binding = batch.get(key, {})
            provider, route = resident_backend.execution_account_key(row, binding)
            if not (row["quota_closed"] or row["reopened"] or not route or (provider, route) in low
                    or row["auto_select"] and not has_session_binding(binding) and provider in providers
                    or row["automatic"] and (provider, route) in sources):
                continue
            ids.append(rid)
            bindings[key] = binding
            if len(ids) == PAGE_SIZE:
                yield ids, bindings
                ids, bindings = [], {}
        if len(rows) < PAGE_SIZE:
            break
    if ids:
        yield ids, bindings


class QuotaIntakeObserver:
    def watch(self, stop, owns):
        """Subscribe before sampling. Rebuild after reconnect or ownership loss."""
        from management_common.portal.database import _database_schema
        from management_common.state.notifications import CHANNEL, subscribe
        from psycopg import OperationalError
        database = resident_catalog.get_catalog().state_store.database
        catalog = {(_database_schema(schema), "account_catalog") for schema in ("execution_accounts", "model_apis")}
        observed = {(_database_schema(schema), domain) for schema, domain in (
            ("execution_accounts", "account_status"), ("execution_account_observations", "account_quota"),
            ("execution_runtime", "account_quota"))}
        route = (_database_schema("agent"), "chat_route")
        resident = {(database.schema, domain) for domain in ("resident", "resident_session", "input_status")}
        while not stop.is_set():
            try:
                with subscribe(database.dsn, CHANNEL) as subscription:
                    previous = None
                    deadline = None
                    dirty = False
                    residents, sessions = set(), set()
                    while not stop.is_set():
                        if not owns():
                            previous = None
                        elif previous is None or dirty or residents or sessions or (deadline and time.time() >= deadline):
                            if previous is not None and sessions:
                                residents.update(execution_port.sessions().resident_ids_for_sessions(sessions))
                            accounts = _accounts()
                            now = time.time()
                            facts = _facts(accounts, now)
                            deadline = min((t for a in accounts if (t := observation_deadline(a, now))), default=None)
                            previous = _reconcile(accounts, facts, previous, residents if previous is not None else set(),
                                                  active=lambda: not stop.is_set() and owns())
                        dirty = False
                        residents.clear()
                        sessions.clear()
                        for event in subscription.notifies(timeout=1, stop_after=1024):
                            parts = event.payload.split(":", 2)
                            if len(parts) != 3:
                                continue
                            source, key = tuple(parts[:2]), parts[2].split(":", 1)[0]
                            if source in catalog or (key == "*" and (source in observed or source in resident or source == route)):
                                previous = None
                            elif source in observed:
                                dirty = True
                            elif source == route and key:
                                sessions.add(key)
                            elif source in resident and key:
                                residents.add(key)
            except (OperationalError, OSError, RuntimeError, ValueError):
                logging.getLogger(__name__).exception("Quota subscription interrupted")
                stop.wait(1)


def _reconcile(accounts, facts, previous, residents, *, active):
    catalog = resident_catalog.get_catalog()
    targets = sorted(residents)
    for offset in range(0, len(targets), PAGE_SIZE):
        if not active():
            return None
        _apply_page(catalog, accounts, targets[offset:offset + PAGE_SIZE])
    for ids, bindings in _candidate_pages(catalog, facts, previous, "", residents):
        if not active():
            return None
        _apply_page(catalog, accounts, ids, bindings)
    return facts


def reconcile_quota_intake(after="", *, resident_ids=None):
    """Reconcile one explicit batch or keyset page from committed observations."""
    catalog = resident_catalog.get_catalog()
    accounts = _accounts()
    if resident_ids is None:
        pages = _candidate_pages(catalog, _facts(accounts, time.time()), None, after, set())
        ids, bindings = next(pages, ([], {}))
    else:
        ids, bindings = resident_ids, None
    if ids:
        _apply_page(catalog, accounts, ids, bindings)
    return ids[-1] if len(ids) == PAGE_SIZE else ""


def _apply_page(catalog, accounts, ids, bindings=None):
    by_id = {account["account_id"]: account for account in accounts}
    providers = {account["provider"] for account in accounts}
    resolver = _resident_quota_account_resolver(accounts)

    def resolve(record, binding):
        if resident_backend.execution_provider(record) in providers:
            return resolver(record, binding)
        return ""

    database = catalog.state_store.database
    # Admission decisions use committed settings, not the display projection.
    with database.snapshot():
        records = catalog.get_identity_records(ids)
    if bindings is None:
        bindings = resident_backend.session_routes_for_bindings(
            resident_backend.execution_binding_id(r) for r in records)
    notices = []
    with family_facade.membership_projection(r["resident_id"] for r in records):
        for record in records:
            if not resident_catalog.registration_ready(record):
                continue
            if family_facade.is_facade(record):
                if _needs_change(record, "open"):
                    _recover_facade_intake(record)
                continue
            binding = bindings.get(resident_backend.execution_binding_id(record), {})
            account_id = resolve(record, binding)
            account = by_id.get(account_id, {})
            target = observed_intake(account, time.time())
            policy = resident_record_domain.resident_quota_override(record)
            quota = account.get("quota_reserve") or {}
            manual = target == "closed" and threshold_release_applies(policy, account_id, quota, time.time())
            expire = bool(policy.get("threshold_scope") and not manual)
            released = manual or (target == "closed" and not quota.get("used_up")
                                  and resident_session_credits.override_enabled(record))
            if released:
                target = "open"
            if record.get("family"):
                notices.append((record, account, target == "closed"))
            if str(record.get("intake_transition_id") or "").startswith("quota:rejected:"):
                from .resident.quota_rejection import wake_on_observation
                wake_on_observation(database, record)
                continue
            if expire or _needs_change(record, target):
                if _apply(record, target, account_id, account, resolve, binding, released=released, expire=expire):
                    record = catalog.get_admission(record["resident_id"])
            if target == "closed" and should_switch_closed_account(record):
                try:
                    _migrate_closed(catalog, record, record["execution_settings"], account, accounts)
                except Exception:
                    logging.getLogger(__name__).exception("Quota close migration deferred for %s", record["resident_id"])
    if notices:
        try:
            low_quota.observe(database, notices, accounts)
        except Exception:
            logging.getLogger(__name__).exception("Quota notice batch failed")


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
    # The turn may have reported recovery after the observer took its page
    # snapshot. Recheck outside the Resident lock before committing a switch.
    if not transition.startswith("quota:rejected:") and recheck_quota_closed_intake(current):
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
        if account and observed_intake(account, time.time()) == "open":
            return _apply(record, "open", account_id, account, resolve, binding, released=False)
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown, TimeoutError, ValueError) as error:
        # Keep accepting the input into its queue; the observer retries independently.
        logging.getLogger(__name__).warning("Quota recheck deferred for %s: %s",
                                            record["resident_id"], type(error).__name__)


def _recover_facade_intake(snapshot):
    # A role can be published after its Resident's first quota observation.
    # Facades do not execute on the retained account. Recheck membership in
    # the write transaction and leave manual and rejection transitions alone.
    rid = snapshot["resident_id"]
    with resident_record_domain.state_lock(rid):
        current = resident_record_domain.find_resident_canonical(rid)
        if (not current or not _needs_change(current, "open")
                or current.get("intake_transition_id") != snapshot.get("intake_transition_id")
                or resident_record_domain.lifecycle_operations().pending(rid)
                or not family_facade.is_facade(current)):
            return
        resident_input_queue_domain.commit_resident_intake_state(current, "open")
    wake_execution_binding(rid)


def _apply(snapshot, target, account_id, account, resolve, binding, *, released, expire=False):
    rid = snapshot["resident_id"]
    with resident_record_domain.state_lock(rid):
        current = resident_record_domain.find_resident_canonical(rid)
        if (not current or (not expire and not _needs_change(current, target)) or family_facade.is_facade(current)
                or current.get("intake_transition_id") != snapshot.get("intake_transition_id")
                or current.get("quota_reserve_override") != snapshot.get("quota_reserve_override")
                or resident_record_domain.lifecycle_operations().pending(rid)
                or not released and observed_intake(account, time.time()) != target):
            return
        current_binding = resident_backend.session_record(current)
        if (current_binding.get("provider_session_ref") != binding.get("provider_session_ref")
                or resolve(current, current_binding) != account_id):
            return
        with resident_catalog.get_catalog().state_store.database.transaction():
            cleared = expire and resident_record_domain.clear_threshold_release(current)
            if not _needs_change(current, target):
                if cleared:
                    resident_record_domain.save_resident_record(current, commit_configuration=True)
                return cleared
            resident_input_queue_domain.commit_resident_intake_state(
                current, target, quota_close=target == "closed", commit_configuration=cleared)
    if target == "open":
        wake_execution_binding(rid)
    return True
