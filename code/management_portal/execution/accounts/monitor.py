"""Collect adapter observations; publish one account contract to all clients."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from functools import partial
import json
import logging
import sys
import threading
import time

from .quota import POLL_SECONDS

# Account deadlines are independent of the passive polling cadence. Start
# before expiry to leave room for native request latency; failures remain due
# and retry through the same durable 10-minute admission gate.
READING_REFRESH_LEAD_SECONDS = 60
MIN_READ_INTERVAL_SECONDS = 600
CATALOG_SYNC_INTERVAL_SECONDS = 6 * 3600
from ..activity_redaction import redact_sensitive_text
from .usage_store import AccountUsageStore
from .observation_store import AccountObservationStore, READING_EXPIRES_SECONDS, merge_windows
from .login import login_store, now as login_now
from ..providers.failures import is_authentication_failure


logger = logging.getLogger(__name__)


def _subscription(account):
    kind = getattr(account, "kind", "")
    return kind == "subscription_login" if kind else (
        account.provider == "codex" or account.provider == "claude" and account.quota_policy == "reserve")


def _rationed_quota(sample):
    """The scheduler's quota reading, valid as long as reads are rationed.

    A reading stays usable for READING_EXPIRES_SECONDS and until the first of
    its windows resets; Close thresholds then work on it between real reads.
    """
    quota = dict(sample.get("quota") or {"status": "unknown"})
    if quota.get("status") == "unknown":
        return quota
    from ..quota_reset_time import reset_epoch_seconds
    resets = [reset_epoch_seconds(w.get('resets_at'))
              for w in quota.get('windows') or sample.get('rate_limits') or [] if isinstance(w, dict)]
    resets = [r for r in resets if r is not None]
    quota["max_age_seconds"] = READING_EXPIRES_SECONDS
    quota["valid_until"] = min(resets) if resets else None
    return quota


class AccountMonitor:
    def __init__(self, accounts, scheduler, *, usage_store=None, login_state_store=None,
                 observation_store=None):
        self.accounts, self.scheduler = accounts, scheduler
        from ..providers.balance_adapters import BillingObservations
        self.billing = BillingObservations()
        self._samples = {}
        # Only serialize publication, never hold this lock across a Provider read.
        self._quota_writes = {}
        self._usage = {}
        self._usage_store = usage_store if usage_store is not None else AccountUsageStore()
        self._observation_store = observation_store if observation_store is not None else AccountObservationStore()
        self._login_store = login_state_store if login_state_store is not None else login_store()
        for account in accounts.accounts():
            if self._reads_usage(account):
                self._usage[account.account_id] = self._stored_usage(account)
        self._last_refresh_request = 0.0
        self._manual_quota_requested = False
        self._requested_quota_accounts = set()
        self._refresh_requests = {}
        self._refresh_refused = False
        self._refreshing = False
        self._inflight = {}
        self._catalog_sync = None
        self._catalog_versions = {}
        self._next_catalog_check = 0.0
        self._observing = set()
        self._last_read_attempt = {}
        self._last_good_read = {}
        self._antigravity_resets = {}
        for account in accounts.accounts():
            state = self._observation_store.state(account.provider, account.account_id)
            if not isinstance(state, dict):
                continue
            if state.get('attempted_at') is not None:
                self._last_read_attempt[account.account_id] = state['attempted_at']
            if state.get('success_at') is not None:
                self._last_good_read[account.account_id] = state['success_at']
                self._samples[account.account_id] = state.get('sample') or {}
                if account.provider == "antigravity":
                    # Display replay drops expired windows; scheduling still needs
                    # the reset points from the last successful native observation.
                    self._antigravity_resets[account.account_id] = self._observed_resets(
                        self._samples[account.account_id], state['success_at'])
            restored = self._observation_store.restore_sample(account.provider, account.account_id, now=time.time())
            if isinstance(restored, dict) and (restored.get('rate_limits') or restored.get('checked_at')):
                self._samples[account.account_id] = restored
        self._lock = threading.RLock()
        self.stopped, self.wakeup = threading.Event(), threading.Event()
        from .observation import ObservationLifetime
        self.observations = ObservationLifetime()
        self.thread = threading.Thread(target=self._run, name="execution-account-status", daemon=True)

    def _stored_usage(self, account):
        try:
            return self._usage_store.read(account.provider, account.account_id)
        except Exception:
            logger.warning("Could not load saved account usage for %s", account.account_id)
            return {}

    def refresh_account(self, account, *, force=False, passive=False):
        # Reserve atomically before dispatch. Positively unsent failures release
        # their own slot; dispatched/uncertain failures retain the 10m cooldown.
        previous_attempt = None
        if not passive:
            with self._lock:
                now = time.time()
                previous_state = self._observation_store.state(account.provider, account.account_id)
                previous_attempt = previous_state.get('attempted_at') if isinstance(previous_state, dict) else None
                if not self._observation_store.claim(account.provider, account.account_id,
                        now=now, interval=MIN_READ_INTERVAL_SECONDS):
                    state = self._observation_store.state(account.provider, account.account_id)
                    if state.get('attempted_at') is not None:
                        self._last_read_attempt[account.account_id] = state['attempted_at']
                    self._refresh_refused = True
                    self._last_refresh_request = state.get('attempted_at') or now
                    if not self._passive_read(account):
                        return
                    # An admitted asynchronous /usage may have finished since
                    # the last poll. Read its result during the query cooldown.
                    passive = True
                else:
                    self._last_read_attempt[account.account_id] = now
        # Every refresh the monitor already performs is appended to the history log;
        # recording never triggers an extra Provider read.
        started_at, error_code = time.time(), ''
        try:
            with self.observations.scope():
                self._refresh_account(account, force=force, passive=passive)
        except InterruptedError:
            if not self.stopped.is_set():
                error_code = 'InterruptedError'
                raise
        except Exception as error:
            error_code = type(error).__name__
            raise
        finally:
            if not self.stopped.is_set():
                with self._lock:
                    sample = deepcopy(self._samples.get(account.account_id) or {})
                if error_code:
                    sample.update(status='unavailable', error_code=error_code)
                if not passive and sample.get('quota_request_sent') is False:
                    if self._observation_store.release_unsent(account.provider, account.account_id,
                            attempted_at=now, previous_attempt=previous_attempt):
                        with self._lock:
                            if previous_attempt is None:
                                self._last_read_attempt.pop(account.account_id, None)
                            else:
                                self._last_read_attempt[account.account_id] = previous_attempt
                try:
                    self._observation_store.append(account.provider, account.account_id, sample,
                        started_at=started_at, finished_at=time.time(), forced=force)
                except Exception as error:
                    # Persistence failure must not turn a good quota read into a bad one.
                    logger.warning('Account refresh history write failed for %s (%s)',
                                   account.account_id, type(error).__name__)

    def observe_turn(self, account, evidence):
        """A claimed turn reports quota only. It cannot refresh login, credits or polling deadlines."""
        from .quota import finite_number
        from ..quota_reset_time import normalize_reset_windows

        if (not account or not _subscription(account) or not account.quota_enabled
                or account.route_id != evidence.get("route_id") or self.stopped.is_set()):
            return False
        quota = evidence.get("quota") or {}
        now = time.time()
        at = quota.get("observed_at")
        if not finite_number(at) or not 0 <= now - at < READING_EXPIRES_SECONDS or not quota.get("complete"):
            return False
        windows = evidence.get("rate_limits") or []
        if not windows or any(w.get("observed_at") != at or not finite_number(w.get("resets_at"))
                              or w["resets_at"] <= now for w in windows):
            return False
        sample = normalize_reset_windows({"status": "ok", "checked_at": at,
                                          "quota": quota, "rate_limits": windows}, now)
        if not self._publish_sample(account, sample, turn=True):
            return False
        self._notify_sample()
        return True

    def _publish_sample(self, account, sample, *, turn=False):
        aid = account.account_id
        with self._lock:
            writer = self._quota_writes.setdefault(aid, threading.Lock())
        with writer:
            with self._lock:
                previous = self._samples.get(aid) or {}
            if turn:
                at = sample["checked_at"]
                if at <= (previous.get("checked_at") or 0):
                    return False
                # One missing plan window must not lift the hold of another.
                reported = {w["id"] for w in sample["rate_limits"]}
                if any(w.get("quota_group") == account.provider and w.get("id") not in reported
                       and (w.get("resets_at") or 0) > at for w in previous.get("rate_limits") or []):
                    return False
                sample = merge_windows(sample, previous, now=time.time())
                sample["credits"] = previous.get("credits")
            elif previous.get("quota_source") == "turn" and (
                    (sample.get("quota") or {}).get("observed_at") or sample["checked_at"]) < previous["checked_at"]:
                return False
            if account.quota_enabled and self.scheduler.quota_reserve_enabled:
                credit = sample.get("credits") or {}
                self.scheduler.update_account_quota(aid, {
                    **_rationed_quota(sample),
                    "credits": {**credit, "observed_at": credit.get("observed_at") if turn else sample["checked_at"],
                                "authenticated": sample.get("status") == "ok"
                                and self._login_store.login_state(aid) == "logged_in"},
                })
            with self._lock:
                if turn:
                    sample.update(quota_source="turn", selection_catalog=(self._samples.get(aid) or {}).get("selection_catalog") or {})
                self._samples[aid] = sample
            if turn:
                try:
                    self._observation_store.append(account.provider, aid, sample,
                                                   started_at=at, finished_at=time.time(), forced=False)
                except Exception as error:
                    logger.warning("Turn quota history write failed for %s (%s)", aid, type(error).__name__)
        return True

    def _refresh_account(self, account, *, force=False, passive=False):
        observed_at = login_now()
        try:
            sample = (self.accounts.observe(account, force=force, passive=True) if passive
                      else self.accounts.observe(account, force=force))
            if self.stopped.is_set():
                return  # Cancellation is not a fresh quota or login observation.
            sample["checked_at"] = time.time()
            from ..quota_reset_time import normalize_reset_windows
            sample = normalize_reset_windows(sample, sample['checked_at'])
            if sample.get('status') != 'unavailable':
                with self._lock:
                    sample = merge_windows(sample, self._samples.get(account.account_id) or {},
                                           now=sample['checked_at'])
            if not passive and sample.get("status") in {"ok", "available"}:
                self._observation_store.save_success(account.provider, account.account_id,
                                                    sample, now=sample['checked_at'])
                with self._lock:
                    self._last_good_read[account.account_id] = sample["checked_at"]
                    if account.provider == "antigravity":
                        self._antigravity_resets[account.account_id] = self._observed_resets(
                            sample, sample["checked_at"])
            if _subscription(account):
                if "login_observation" in sample:
                    state = sample["login_observation"]
                    try:
                        source_time = datetime.fromisoformat(sample.get("login_observed_at") or "")
                    except (TypeError, ValueError):
                        source_time = None
                    if state in {"logged_in", "login_expired", "logged_out"} and source_time is not None and source_time.tzinfo is not None:
                        self._login_store.observe(account.account_id, state, observed_at=source_time)
                elif is_authentication_failure(sample.get("error_code") or sample.get("error", ""), provider=account.provider):
                    self._login_store.observe(account.account_id, "login_expired", observed_at=observed_at)
                elif sample.get("status") in {"ok", "available"}:
                    self._login_store.observe(account.account_id, "logged_in", observed_at=observed_at)
            if sample.get("status") == "unavailable":
                with self._lock:
                    sample = self._failed_sample(account, sample)
            if account.billing_account_id and account.quota_policy != "reserve":
                from .quota import finite_number
                balance = self.billing.observe(account.billing_account_id)
                if self.stopped.is_set():
                    return
                sample["balance"] = balance
                try:
                    observed = datetime.fromisoformat(balance.get("updated_at", "").replace("Z", "+00:00")).timestamp()
                except (TypeError, ValueError):
                    observed = 0
                known = balance.get("status") == "ok" and balance.get("metric_kind") == "balance" and not balance.get("stale") and bool(balance.get("currency")) and finite_number(balance.get("amount"))
                sample["quota"] = {"status": "available" if known else "unknown", "complete": known,
                                   "remaining_balance": balance.get("amount") if known else None,
                                   "currency": balance.get("currency", ""), "observed_at": observed, "max_age_seconds": 120}
            with self._lock:
                catalog = (self._samples.get(account.account_id) or {}).get("selection_catalog") or {}
            self._publish_sample(account, {**sample, "selection_catalog": catalog})
            if not passive:
                self._refresh_catalog(account)
        except Exception as error:
            if self.stopped.is_set():
                return
            from .observation import AccountReadNotSent
            unsent = isinstance(error, AccountReadNotSent)
            if unsent:
                error = error.__cause__ or error
            if is_authentication_failure(error, provider=account.provider):
                error_code, message = "provider_authentication_failed", "登录凭据失效，请重新登录"
                if _subscription(account):
                    self._login_store.observe(account.account_id, "login_expired", observed_at=observed_at)
            elif isinstance(error, TimeoutError):
                error_code, message = "account_read_timeout", "额度读取超时，请稍后重试"
            else:
                error_code, message = "account_read_unavailable", "账号用量暂不可读取"
            with self._lock:
                previous = self._samples.get(account.account_id) or {}
                if previous.get("error_code") != error_code:
                    logger.warning("Account observation failed for %s (%s)", account.account_id, error_code)
                self._samples[account.account_id] = self._failed_sample(account, {
                    "status": "unavailable", "error_code": error_code,
                    "error_kind": type(error).__name__, "quota_request_sent": False if unsent else None,
                    "error": message, "refreshing": False})
            if account.quota_enabled and self.scheduler.quota_reserve_enabled:
                self.scheduler.update_account_quota(account.account_id, {"status": "unknown", "credits": {}})
        if not self.stopped.is_set() and not passive:
            self.refresh_usage(account)

    def _failed_sample(self, account, sample):
        previous = deepcopy(self._samples.get(account.account_id) or {})
        if account.provider == "claude" and "rate_limits" in sample:
            sample = merge_windows(sample, previous, now=time.time())
            sample["rate_limits"] = [{**window, "stale": True} for window in sample["rate_limits"]]
        for window in previous.get("rate_limits") or []:
            window["stale"] = True
        for field in ("credits", "refresh_cards", "balance"):
            if isinstance(previous.get(field), dict):
                previous[field]["stale"] = True
        return {**previous, **sample}

    def _reads_usage(self, account):
        # Daily usage buckets describe a subscription; an API key's spend is its balance.
        return callable(getattr(self.accounts.adapters[account.provider], "usage", None)) and _subscription(account)

    def refresh_usage(self, account):
        if self.stopped.is_set():
            return
        if not self._reads_usage(account):
            return
        read = self.accounts.adapters[account.provider].usage
        with self._lock:
            previous = deepcopy(self._usage.get(account.account_id) or {})
        now = time.time()
        retry_after = 1800 if previous.get("status") == "ok" else 60
        if now - previous.get("checked_at", 0) < retry_after:
            return
        try:
            reading = read(account)
            if self.stopped.is_set():
                return
            sample = self._usage_store.save(account.provider, account.account_id, reading, observed_at=now)
            sample["checked_at"] = now
        except Exception as exc:  # noqa: BLE001 - one account's failure keeps its last sample
            if self.stopped.is_set():
                return
            stored = self._stored_usage(account)
            if stored.get("observed_at", 0) > previous.get("observed_at", 0):
                previous = stored
            # Keep why the read failed: a retained stale sample said only "stale",
            # and the Home usage warning could not name the account or the cause.
            error = {"code": type(exc).__name__, "at": now}
            if (previous.get("error") or {}).get("code") != error["code"]:
                print("execution account usage read failed: " + json.dumps({
                    "account_id": account.account_id, "provider": account.provider, "error": error["code"],
                    "message": redact_sensitive_text(str(exc))[:200],
                }, ensure_ascii=False), file=sys.stderr, flush=True)
            sample = {**previous, "checked_at": now, "error": error,
                      "status": "stale" if "daily_buckets" in previous else "unavailable"}
        with self._lock:
            self._usage[account.account_id] = sample

    def _refresh_catalog(self, account, *, discover=False):
        with self._lock:
            catalog = (self._samples.get(account.account_id) or {}).get("selection_catalog") or {}
        try:
            native = self.accounts.runtime_catalog(account.account_id)
            now = time.time()
            if discover and account.provider == "antigravity" and not (
                    native.get("models") and native.get("expires_at", 0) > now):
                # Explicit catalog discovery has its own admission slot. It must
                # neither trigger /usage nor postpone a due quota reset read.
                from ..providers.antigravity_accounts import discover_catalog
                if self._observation_store.claim("model_catalog", f"account/{account.account_id}",
                                                 now=now, interval=MIN_READ_INTERVAL_SECONDS):
                    with self.observations.scope():
                        discover_catalog(account.account_id)
                    native = self.accounts.runtime_catalog(account.account_id)
                    now = time.time()
            catalog = {"fresh": True, "checked_at": now,
                       "models": [m if isinstance(m, str) else m["id"] for m in native.get("models", []) if isinstance(m, str) or m.get("enabled", True)],
                       "efforts_by_model": native.get("efforts_by_model", {}), "default_model": native.get("default_model", ""),
                       "default_efforts_by_model": native.get("default_efforts_by_model", {}),
                       "service_tiers_by_model": native.get("service_tiers_by_model", {}),
                       "default_reasoning_effort": native.get("default_reasoning_effort", "")}
            if "expires_at" in native:
                catalog.update(fresh=now < native["expires_at"], expires_at=native["expires_at"],
                               checked_at=native.get("observed_at"))
        except Exception as error:
            # Catalog exceptions may contain credentials or URLs. Keep
            # the failure observable without retaining their raw text.
            error_kind = type(error).__name__
            if catalog.get("error_kind") != error_kind:
                logger.warning("Account catalog read failed for %s (%s): %s",
                               account.account_id, account.provider, error_kind)
            catalog = {"fresh": False, "checked_at": time.time(), "models": [], "error_kind": error_kind}
        # A turn may have reported newer quota during catalog discovery.
        with self._lock:
            current = self._samples.get(account.account_id) or {}
            self._samples[account.account_id] = {**current, "selection_catalog": catalog}

    def _sync_model_catalogs(self):
        from ..providers.model_api.api_catalog import sync_candidates, sync_catalog

        try:
            with self.observations.scope():
                for entry, version in sync_candidates():
                    if self.stopped.is_set():
                        return
                    api_id = entry["id"]
                    try:
                        # One slot per API across restarts and all of its Harness routes.
                        due = self._observation_store.claim(
                            "model_catalog", f"catalog/{api_id}", now=time.time(), interval=CATALOG_SYNC_INTERVAL_SECONDS,
                        )
                        if due and sync_catalog(entry, version):
                            version += 1
                        # Rebuild local choices after a restart or registration edit, even
                        # when the next upstream discovery is still hours away.
                        if self._catalog_versions.get(api_id) == version:
                            continue
                        for account in self._observable_accounts():
                            if account.billing_account_id == api_id:
                                self._refresh_catalog(account)
                        self._catalog_versions[api_id] = version
                        self._notify_sample()
                    except Exception as error:
                        if not self.stopped.is_set():
                            logger.warning("Model catalog sync failed for %s (%s)", api_id, type(error).__name__)
        except Exception as error:
            if not self.stopped.is_set():
                logger.warning("Model API registry unavailable for catalog sync (%s)", type(error).__name__)

    def observed_catalog(self, account_id):
        sample = self._samples.get(account_id) or {}
        catalog = sample.get("selection_catalog") or {}
        if not catalog.get("fresh") or ("expires_at" in catalog and time.time() >= catalog["expires_at"]):
            return {}
        return deepcopy(catalog)

    def usage_snapshot(self):
        samples = deepcopy(self._usage.copy())
        items = []
        identities = self.accounts.usage_identities()
        for account in self.accounts.accounts():
            if not self._reads_usage(account):
                continue
            sample = samples.get(account.account_id) or {"status": "loading"}
            backend, account_id = identities.normalize(account.provider, account.account_id)
            items.append({"account_id": account_id, "provider": backend, "usage": sample})
        return {"schema": "tfi.execution-account-usage", "accounts": items, "catalog": self.accounts.usage_catalog()}

    def request_refresh(self, *, manual_quota=False):
        if manual_quota:
            with self._lock:
                self._manual_quota_requested = True
        self._refresh_refused = False
        self._refresh_requests["all"] = True
        self.wakeup.set()

    def request_account_quota(self, account_id):
        with self._lock:
            self._requested_quota_accounts.add(account_id)
            self._refresh_refused = False
            self.wakeup.set()

    @staticmethod
    def _observed_resets(sample, observed_at):
        from ..quota_reset_time import reset_epoch_seconds
        resets = (reset_epoch_seconds(window.get('resets_at'))
                  for window in sample.get('rate_limits') or [] if isinstance(window, dict))
        return tuple(reset for reset in resets if reset is not None and reset > observed_at)

    def _read_deadline(self, account):
        with self._lock:
            if account.provider == "antigravity":
                account_id = account.account_id
                attempted = self._last_read_attempt.get(account_id, float("-inf"))
                # Only a successful observation replaces the pending reset points.
                # A failed attempt delays the next read without consuming the reset.
                next_reset = min(self._antigravity_resets.get(account_id, ()), default=float("inf"))
                return max(next_reset, attempted + MIN_READ_INTERVAL_SECONDS)
            good = self._last_good_read.get(account.account_id)
            sample = self._samples.get(account.account_id) or {}
        if good is None:
            return 0.0
        freshness_deadline = good + READING_EXPIRES_SECONDS - READING_REFRESH_LEAD_SECONDS
        return min((freshness_deadline, *self._observed_resets(sample, good)))

    def _observable_accounts(self):
        from .registrations import disabled_account_ids

        entries = self.accounts.accounts()
        disabled = disabled_account_ids([account.account_id for account in entries])
        states = self._login_store.login_states([a.account_id for a in entries if _subscription(a)])
        return tuple(a for a in entries if a.account_id not in disabled
                     and states.get(a.account_id) != "login_expired")

    def _real_read_due(self, account, now, *, requested):
        return requested or now >= self._read_deadline(account)

    def _passive_read(self, account):
        observes = getattr(self.accounts, "observes_passively", None)
        return callable(observes) and observes(account) is True

    def _run(self):
        # A slow account must not hold the next refresh of every other account.
        # Bound resource use and keep at most one pending observation per identity.
        failed_observations = {}
        poll_error = None
        try:
            with ThreadPoolExecutor(max_workers=32, thread_name_prefix="execution-accounts") as pool:
                while not self.stopped.is_set():
                    with self._lock:
                        force = self.wakeup.is_set()
                        requested_accounts, self._requested_quota_accounts = self._requested_quota_accounts, set()
                        manual_quota = self._manual_quota_requested
                        self._manual_quota_requested = False
                        self.wakeup.clear()
                        refresh_all = self._refresh_requests.pop("all", False)
                        force = refresh_all or force
                        self._refreshing = True
                    accounts = ()
                    try:
                        for account_id, future in list(self._inflight.items()):
                            if future.done():
                                with self._lock:
                                    del self._inflight[account_id]
                                    self._observing.discard(account_id)
                                try:
                                    future.result()
                                    failed_observations.pop(account_id, None)
                                except Exception as error:
                                    if not self.stopped.is_set() and failed_observations.get(account_id) != type(error):
                                        failed_observations[account_id] = type(error)
                                        logger.warning("Account observation failed for %s (%s); retrying next poll",
                                                       account_id, type(error).__name__)
                        now = time.time()
                        accounts = self._observable_accounts()
                        if now >= self._next_catalog_check and (self._catalog_sync is None or self._catalog_sync.done()):
                            self._next_catalog_check = now + MIN_READ_INTERVAL_SECONDS
                            self._catalog_sync = pool.submit(self._sync_model_catalogs)
                        for account in accounts:
                            if self.stopped.is_set():
                                break
                            requested = (manual_quota or account.account_id in requested_accounts
                                         if account.provider == "antigravity" else force)
                            real = self._real_read_due(account, now, requested=requested)
                            # Between real reads, a Provider whose turns already
                            # report quota is read from that cache only.
                            passive = self._passive_read(account)
                            catalog_only = refresh_all and account.provider == "antigravity" and not real
                            if not real and not passive and not catalog_only:
                                continue
                            with self._lock:
                                if account.account_id not in self._inflight:
                                    previous = self._samples.get(account.account_id)
                                    if catalog_only:
                                        future = pool.submit(self._refresh_catalog, account, discover=True)
                                    else:
                                        future = pool.submit(self.refresh_account, account,
                                                             force=force and real, passive=not real)
                                    self._inflight[account.account_id] = future
                                    self._observing.add(account.account_id)
                                    self._inflight[account.account_id].add_done_callback(
                                        partial(self._sample_ready, account.account_id, previous))
                        poll_error = None
                    except Exception as error:
                        if not self.stopped.is_set() and poll_error != type(error):
                            poll_error = type(error)
                            # Directory/database outages are not empty account catalogs.
                            # Keep observations and retry; never log connection strings.
                            logger.warning("Account monitor poll failed (%s); retrying next poll", type(error).__name__)
                    finally:
                        with self._lock:
                            self._refreshing = False
                    if not self.stopped.is_set():
                        # Wake at an account's deadline even when it falls
                        # between passive polls. Overdue failures use the poll
                        # cadence; admission alone determines when to query.
                        remaining = [self._read_deadline(a) - time.time() for a in accounts]
                        self.wakeup.wait(min([POLL_SECONDS, *[r for r in remaining if r > 0]]))
        finally:
            with self._lock:
                self._inflight.clear()
                self._observing.clear()
                self._refreshing = False

    def _sample_ready(self, account_id, previous, future):
        with self._lock:
            if self._inflight.get(account_id) is future:
                self._observing.discard(account_id)
            if self.stopped.is_set() or future.cancelled() or self._samples.get(account_id) is previous:
                return
        self._notify_sample()

    @staticmethod
    def _notify_sample():
        from management_portal.notifications import publish_projection_change
        publish_projection_change("account_quota", "current", fields=["sample"])
        publish_projection_change("home_status", "accounts", fields=["sample"])

    def snapshot(self, *, account_facts=None):
        from .migration_types import migration_type
        from ..providers.catalog import AGENT_PROVIDERS
        health = self.scheduler.health()
        partitions = health.get("capacity_partitions") or {}
        samples = deepcopy(self._samples.copy())
        refreshing = self._refreshing or self.wakeup.is_set() or bool(self._observing)
        retry_after = max(0, MIN_READ_INTERVAL_SECONDS - (time.time() - self._last_refresh_request)) if self._refresh_refused else 0
        from .registrations import registrations
        rows = registrations()
        entries = self.accounts.accounts()
        profiles = self._observation_store.profiles([a.account_id for a in entries])
        if not isinstance(profiles, dict):
            profiles = {}
        enabled = {r["account_id"]: r["enabled"] for r in rows}
        # Missing rows stay distinguishable from a recorded logged_out state:
        # the public registration view still owns legacy credential discovery.
        login_states = self._login_store.login_states({
            *(a.account_id for a in entries if _subscription(a)),
            *(r["account_id"] for r in rows if r["kind"] == "subscription_login"),
        })
        if account_facts is not None:
            account_facts.update(registrations=rows, login_states=login_states)
        items = []
        for account in entries:
            settings = partitions.get(account.capacity_key) or {}
            sample = samples.get(account.account_id) or (
                {"status": "unknown", "rate_limits": []} if account.provider == "antigravity"
                else {"status": "loading", "refreshing": True, "rate_limits": []})
            sample = {**sample, 'subscription': deepcopy(profiles.get(account.account_id) or {})}
            catalog = sample.get("selection_catalog") or {}
            if "expires_at" in catalog and time.time() >= catalog["expires_at"]:
                sample["selection_catalog"] = {**catalog, "fresh": False, "models": [], "default_model": ""}
            # Raw observations feed the scheduler. Its configured quota_reserve
            # is the single public interpretation of the account's threshold.
            sample.pop("quota", None)
            quota = settings.get("quota_reserve") or {}
            # A reading stays current until a read of it fails (refresh_account
            # then marks it stale); its age alone never expires it.
            items.append({**sample, "account_id": account.account_id, "provider": account.provider, "backend_route_id": account.route_id, "billing_account_id": account.billing_account_id,
                          "enabled": enabled.get(account.account_id, True),
                          "active_count": settings.get("active_count", 0), "queued_count": settings.get("queued_count", 0),
                          "login_state": login_states.get(account.account_id, "logged_out") if _subscription(account) else "not_applicable",
                          "max_concurrency": settings.get("limit", account.max_concurrency),
                          "allow_credits": settings.get("allow_credits", False),
                          "credits_supported": settings.get("credits_supported", False),
                          "dispatch_interval_min_seconds": settings.get("dispatch_interval_min_seconds", health.get("dispatch_interval", {}).get("min_seconds", 2)),
                          "dispatch_interval_max_seconds": settings.get("dispatch_interval_max_seconds", health.get("dispatch_interval", {}).get("max_seconds", 6)),
                          "quota_reserve": quota, "close_threshold": settings.get("close_threshold"), "capabilities": {"scheduler_settings": True, "resident_details": True}})
            items[-1]["kind"] = account.kind
            if account.provider in AGENT_PROVIDERS:
                items[-1]["migration_type"] = migration_type(items[-1])
        return {"schema": "tfi.execution-accounts", "accounts": items,
                "exchange_rates": self.billing.exchange_rates_snapshot(),
                "refreshing": refreshing or any(item.get("refreshing") for item in items),
                "refresh_retry_after_seconds": int(retry_after + 0.999)}

    def start(self):
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.wakeup.set()
        try:
            self.observations.close()
        finally:
            if self.thread.is_alive():
                self.thread.join()  # IO owners cancel and reap; do not abandon pool workers.
