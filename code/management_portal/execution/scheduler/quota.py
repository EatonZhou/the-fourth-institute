"""Stored account observations and thresholds for Resident intake changes."""
from __future__ import annotations

import time
from typing import Any

from ..accounts.quota import (close_threshold as account_close_threshold, quota_state, supports_credits,
                              credits_available, threshold_release_applies)
from management_common.portal.database import _database_schema


class SchedulerQuota:
    """Account quota states and the quota reserve policy."""

    def __init__(self, accounts: Any, *, quota_reserve_enabled: bool) -> None:
        self.accounts = accounts
        self.quota_reserve_enabled = quota_reserve_enabled

    @property
    def quota_capacity_keys(self):
        return {account.capacity_key for account in self.accounts.accounts() if account.quota_enabled}

    def account_quota(self, connection, capacity_key: str) -> dict[str, Any]:
        states, _ = self.quota_states(connection, {capacity_key}, set(), now=time.time())
        return states[capacity_key]

    def quota_states(self, connection, capacity_keys, binding_ids, *, now, account_snapshot=None):
        """Read quota samples, thresholds and overrides once for a scheduling pass."""
        policies = {row["capacity_key"]: dict(row) for row in connection.execute(
            "SELECT capacity_key,quota,quota_threshold,quota_credits FROM capacity_settings WHERE capacity_key=ANY(%s)",
            (list(capacity_keys),),
        ).fetchall()} if capacity_keys else {}
        bindings = [binding for binding in binding_ids if binding]
        overrides = {}
        if bindings:
            residents = f'"{_database_schema("society")}".residents'
            main_ids = [binding.removeprefix("resident:") for binding in bindings if binding.startswith("resident:")]
            rows = connection.execute(
                f"SELECT quota_reserve_override_json AS policy FROM {residents} WHERE resident_id=ANY(%s) "
                "AND quota_reserve_override_json->>'binding_id'='resident:'||resident_id "
                f"UNION ALL SELECT credits_preparation_policy FROM {residents} "
                "WHERE credits_preparation_policy IS NOT NULL AND credits_preparation_policy->>'binding_id'=ANY(%s)",
                (main_ids, bindings),
            )
            for row in rows:
                policy = row["policy"] or {}
                if policy.get("enabled") is True and policy["binding_id"] in bindings:
                    overrides[policy["binding_id"]] = policy
        accounts = {account.capacity_key: account for account in (
            self.accounts.accounts() if account_snapshot is None else account_snapshot
        )}
        states = {}
        for key in capacity_keys:
            policy = policies.get(key, {})
            sample = policy.get("quota") or {}
            threshold = account_close_threshold(accounts[key], sample, policy.get("quota_threshold") or {})
            states[key] = quota_state(sample, now=now, threshold=threshold,
                allow_credits=(policy.get("quota_credits") or {}).get("allow_credits") is True,
                credits_supported=supports_credits(accounts[key]))
        scoped = {binding: policy["credits_scope"] for binding, policy in overrides.items()
                  if "credits_scope" in policy}
        if scoped:
            from ..agent_data.data_store import AgentDataStore
            refs = [binding for binding, scope in scoped.items() if "provider_session_ref" in scope]
            sessions = AgentDataStore().provider_binding_routes(refs) if refs else {}
            by_id = {account.account_id: account for account in accounts.values()}
            for binding, scope in scoped.items():
                account = by_id.get(scope["account_id"])
                sample = states.get(account.capacity_key, {}) if account else {}
                if (not credits_available(sample, now=now) or
                        ("provider_session_ref" in scope and
                         sessions.get(binding, {}).get("provider_session_ref") != scope["provider_session_ref"])):
                    overrides.pop(binding)
        by_account = {a.account_id: states.get(a.capacity_key, {}) for a in accounts.values()}
        for binding, policy in list(overrides.items()):
            if "credits_scope" not in policy:
                aid = (policy.get("threshold_scope") or {}).get("account_id")
                if not threshold_release_applies(policy, aid, by_account.get(aid, {}), now):
                    overrides.pop(binding)
        return states, overrides

    def credit_settings(self, connection, capacity_key):
        account = next((a for a in self.accounts.accounts() if a.capacity_key == capacity_key), None)
        row = connection.execute('SELECT quota_credits AS value FROM capacity_settings WHERE capacity_key=%s', (capacity_key,)).fetchone()
        return {"allow_credits": ((row["value"] or {}) if row else {}).get("allow_credits") is True,
                "credits_supported": supports_credits(account)}

    def close_threshold(self, connection, capacity_key, sample=None):
        account = next(a for a in self.accounts.accounts() if a.capacity_key == capacity_key)
        if sample is None:
            row = connection.execute('SELECT quota AS value FROM capacity_settings WHERE capacity_key=%s', (capacity_key,)).fetchone()
            sample = (row["value"] or {}) if row else {}
        row = connection.execute('SELECT quota_threshold AS value FROM capacity_settings WHERE capacity_key=%s', (capacity_key,)).fetchone()
        return account_close_threshold(account, sample, (row["value"] or {}) if row else {})
