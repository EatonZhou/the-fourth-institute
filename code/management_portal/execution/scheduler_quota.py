"""Quota protection: account quota samples, Close thresholds and the reserve they enforce."""
from __future__ import annotations

import time
from typing import Any

from .account_quota import close_threshold as account_close_threshold, quota_state, supports_credits, credits_available
from .scheduler_capacity import SchedulerCapacity
from .scheduler_rows import json_object
from .account_session_credits import override_allows


class SchedulerQuota:
    """Account quota states and the quota reserve policy."""

    def __init__(self, accounts: Any, *, capacity: SchedulerCapacity,
                 quota_reserve_enabled: bool) -> None:
        self.accounts = accounts
        self.capacity = capacity
        self.quota_reserve_enabled = quota_reserve_enabled

    @property
    def quota_capacity_keys(self):
        return {account.capacity_key for account in self.accounts.accounts() if account.quota_enabled}

    def account_quota(self, connection, capacity_key: str) -> dict[str, Any]:
        states, _ = self.quota_states(connection, {capacity_key}, set(), now=time.time())
        return states[capacity_key]

    def quota_states(self, connection, capacity_keys, binding_ids, *, now, account_snapshot=None):
        """Read quota samples, thresholds and overrides once for a scheduling pass."""
        keys = [prefix + key for key in capacity_keys for prefix in ("quota:", "quota_threshold:", "quota_credits:")]
        keys.extend("quota_override:" + binding for binding in binding_ids if binding)
        metadata = {row["key"]: json_object(row["value"]) for row in connection.execute(
            "SELECT key,value FROM execution_store_meta WHERE key=ANY(%s)", (keys,),
        ).fetchall()} if keys else {}
        accounts = {account.capacity_key: account for account in (
            self.accounts.accounts() if account_snapshot is None else account_snapshot
        )}
        states = {}
        for key in capacity_keys:
            sample = metadata.get("quota:" + key, {})
            threshold = account_close_threshold(accounts[key], sample, metadata.get("quota_threshold:" + key, {}))
            states[key] = quota_state(sample, now=now, threshold=threshold,
                allow_credits=metadata.get("quota_credits:" + key, {}).get("allow_credits") is True,
                credits_supported=supports_credits(accounts[key]))
        overrides = {binding: metadata["quota_override:" + binding] for binding in binding_ids
                     if metadata.get("quota_override:" + binding, {}).get("enabled") is True}
        scoped = {binding: policy["credits_scope"] for binding, policy in overrides.items()
                  if "credits_scope" in policy}
        if scoped:
            from .agent_data_store import AgentDataStore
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
        return states, overrides

    def credit_settings(self, connection, capacity_key):
        account = next((a for a in self.accounts.accounts() if a.capacity_key == capacity_key), None)
        row = connection.execute('SELECT value FROM execution_store_meta WHERE key=%s', (f"quota_credits:{capacity_key}",)).fetchone()
        return {"allow_credits": (json_object(row["value"]) if row else {}).get("allow_credits") is True,
                "credits_supported": supports_credits(account)}

    def close_threshold(self, connection, capacity_key, sample=None):
        account = next(a for a in self.accounts.accounts() if a.capacity_key == capacity_key)
        if sample is None:
            row = connection.execute('SELECT value FROM execution_store_meta WHERE key=%s', (f"quota:{capacity_key}",)).fetchone()
            sample = json_object(row["value"]) if row else {}
        row = connection.execute('SELECT value FROM execution_store_meta WHERE key=%s', (f"quota_threshold:{capacity_key}",)).fetchone()
        return account_close_threshold(account, sample, json_object(row["value"]) if row else {})

    def quota_paused(self, connection, request: dict[str, Any]) -> bool:
        if not self.quota_reserve_enabled:
            return False
        capacity_key = self.capacity.capacity_key(request)
        if capacity_key not in self.quota_capacity_keys:
            return False
        binding_id = str((request.get("session") or {}).get("binding_id") or "")
        quotas, overrides = self.quota_states(connection, {capacity_key}, {binding_id}, now=time.time())
        account = self.accounts.for_request(request)
        return (quotas[capacity_key]["automatic_paused"] and not override_allows(
            overrides, binding_id, account.account_id if account else "", request.get("execution_id", "")))
