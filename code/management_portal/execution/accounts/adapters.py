"""Native account configuration and observations at the backend boundary."""
from __future__ import annotations

from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry

import json
import logging
import time
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from .types import ExecutionAccount
from ..providers.codex.route_media import api_registration as codex_api_registration
from ..providers.declarations import DECLARATIONS
from .subscription_tier import tier_sample

ACCOUNT_WIDE_CLAUDE_WINDOWS = frozenset({"five_hour", "seven_day"})

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class CodexAccountRoute:
    account_id: str
    codex_home: Path
    socket_path: Path
    max_concurrency: int
    registration_id: str = ""
    kind: str = "subscription_login"
    # The Model API an api_profile route authenticates with.
    api_id: str = ""


class CodexRoutes:
    """Codex route projection of registered identities; never reads YAML."""

    def __init__(self):
        self._refresh_lock = threading.Lock()
        self._load()

    def _load(self):
        from .registrations import registrations
        from management_common.provider.account_paths import registered_home
        from .hosting import codex_socket_path
        from management_common.portal.database import _database_schema
        from management_common.state.notifications import generations
        token = generations().snapshot(_database_schema("execution_accounts") + ":account_catalog:*")
        rows = registrations("codex")
        accounts = {row["route_id"]: CodexAccountRoute(
            row["route_id"], registered_home(row), codex_socket_path(row["account_id"]),
            row["max_concurrency"], row["account_id"],
            row["kind"], row["config"].get("api_id", "")) for row in rows}
        self._route_map = accounts, {row["account_id"]: row["route_id"] for row in rows}
        self._catalog_token = token

    def _refresh(self):
        from management_common.state.notifications import generations
        clock = generations()
        if not clock.current(self._catalog_token):
            with self._refresh_lock:
                if not clock.current(self._catalog_token):
                    self._load()
        return self._route_map

    def get(self, account_id):
        accounts, aliases = self._refresh()
        key = str(account_id or "").strip().lower()
        try:
            return accounts[aliases.get(key, key)]
        except KeyError:
            raise ValueError(f"unknown Codex account route: {key}") from None

    def routes(self):
        accounts, _ = self._refresh()
        return tuple(accounts.values())

    def default_for_new_session(self, options=None):
        from .selection import select
        options = options or {}
        row = select("codex", model=options.get("model", ""), effort=options.get("reasoning_effort", ""))
        return self.get(row["route_id"])

    def find_thread_rollout(self, account_id, backend_session_id, *, include_archived=True):
        thread = str(backend_session_id or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread):
            return None
        route = self.get(account_id)
        for name in ("sessions", "archived_sessions") if include_archived else ("sessions",):
            root = route.codex_home / name
            visited = set()
            for directory, children, filenames in os.walk(root, followlinks=True):
                try:
                    stat = os.stat(directory)
                except OSError:
                    children.clear()
                    continue
                identity = (stat.st_dev, stat.st_ino)
                if identity in visited:
                    children.clear()
                    continue
                visited.add(identity)
                for filename in sorted(filenames):
                    if filename.endswith(f"{thread}.jsonl"):
                        rollout = Path(directory) / filename
                        if rollout.is_file():
                            return rollout
        return None


def reset_cards(payload, *, observed_at):
    value = payload.get('rateLimitResetCredits')
    count = value.get('availableCount') if isinstance(value, dict) else None
    if type(count) is not int or count < 0:
        return {'status': 'unknown', 'available_count': None, 'cards': None}
    rows = value.get('credits')
    keys = ('id', 'resetType', 'status', 'grantedAt', 'expiresAt', 'title', 'description')
    return {'status': 'observed', 'source': 'codex.account/rateLimits/read',
            'observed_at': observed_at, 'available_count': count,
            'cards': [{k: v for k, v in row.items() if k in keys and
                       (v is None or type(v) in (str, int, float))}
                      for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None}


class CodexAccounts:
    provider = "codex"

    @staticmethod
    def read_subscription_profile(account, accounts):
        from management_portal.execution.providers.codex_app_server_client import client_for_socket
        route = accounts.adapters['codex'].registry.get(account.route_id)
        result = client_for_socket(route.socket_path).request('account/read', {'refreshToken': False}, timeout=15)
        plan = (result.get('account') or {}).get('planType')
        return tier_sample({'id': plan, 'name': plan}, source='codex.account/read')

    def __init__(self, registry=None, *, account_registry=None, provider_registry=None):
        self.registry = registry or account_registry or CodexRoutes()

    def accounts(self):
        return tuple(self._account(route) for route in self.registry.routes())

    @staticmethod
    def _account(route):
        name = route.account_id.removeprefix("codex_")
        kind = getattr(route, "kind", "subscription_login")
        # An API key is billed by its Model API balance, not a subscription quota.
        api = kind == "api_profile"
        return ExecutionAccount(getattr(route, "registration_id", "") or f"codex_{name}", "codex", route.account_id,
                                f"codex:{name}", route.max_concurrency, "none" if api else "reserve", (name,),
                                billing_account_id=route.api_id if api else "", kind=kind)

    def resolve(self, route_id, options, *, bound=False):
        if bound and not route_id:
            raise ValueError("existing session requires an account route")
        route = self.registry.get(route_id) if route_id else self.registry.default_for_new_session(options=options)
        return self._account(route)

    api_registration = staticmethod(codex_api_registration)

    @classmethod
    def route_upstream(cls, route):
        # An API key reaches its own Model API, a service Portal has no probe for.
        return "model_api" if cls.api_registration(route) else ""

    @classmethod
    def route_takes_images(cls, route):
        # A Model API declares no image input for its models.
        return cls.api_registration(route) is None

    def canonical_route(self, route_id):
        if not str(route_id or "").strip():
            return ""
        try:
            return self.resolve(str(route_id).strip().lower(), {}).route_id
        except ValueError:
            return ""

    def resident_selection(self, source_route):
        from .registrations import registrations
        accounts = self.accounts()
        source = self.canonical_route(source_route)
        disabled = {row["account_id"] for row in registrations("codex") if not row["enabled"]}
        public_ids = {account.route_id: account.account_id for account in accounts}
        selectable = {route: account_id for route, account_id in public_ids.items() if account_id not in disabled}
        default = source if source in selectable else ""
        return {
            "enabled": True,
            "account_ids": list(selectable.values()),
            "source_account_id": public_ids.get(source, ""),
            "default_account_id": selectable.get(default, ""),
            "copy_context_when_changed": True,
        }

    def derive_resident_account(self, source_route, source_has_session, requested, inherited_settings):
        from ..resident import runtime_settings as resident_runtime_settings; from ..providers.codex import runtime_settings as codex_runtime_settings

        source = self.canonical_route(source_route)
        if source_has_session and not source:
            raise RuntimeError("source Codex session has no backend route")
        source = source or self.registry.default_for_new_session().account_id
        target = self.resolve(str(requested or "").strip().lower() or source, {}).route_id
        resolved = codex_runtime_settings.resolve_codex_runtime_configuration(
            inherited_settings, account_id=target,
        )
        settings = resident_runtime_settings.mark_portal_manual_authority(
            resolved,
            actor=str(inherited_settings.get("runtime_settings_authority_by") or ""),
            updated_at=str(inherited_settings.get("runtime_settings_authority_at") or ""),
        )
        return {
            "backend_route_id": target,
            "runtime_settings": settings,
        }

    def catalog(self, account):
        from management_portal.execution.providers.codex_app_server_client import client_for_socket
        from management_portal.execution.providers.codex_capabilities import runtime_catalog
        from ..providers.codex.runtime_settings import resolve_codex_runtime_catalog
        route = self.registry.get(account.route_id)
        if getattr(route, "kind", "") == "api_profile":
            # An API key's models are the ones its Model API declares; model/list
            # describes ChatGPT plans.
            from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
            from ..providers.codex.api_accounts import catalog
            return resolve_codex_runtime_catalog(catalog(shared_ai_provider_registry.get(route.api_id), account.account_id))
        return resolve_codex_runtime_catalog(runtime_catalog(client_for_socket(route.socket_path), account.account_id))

    def usage(self, account):
        from management_portal.execution.providers.codex_app_server_client import client_for_socket
        from .observation import cancelled, check_cancelled
        check_cancelled()
        payload = client_for_socket(self.registry.get(account.route_id).socket_path).request("account/usage/read", {}, timeout=15.0, cancellation_requested=cancelled)
        buckets = payload.get("dailyUsageBuckets")
        if not isinstance(buckets, list):
            raise ValueError("Account usage response is missing daily buckets")
        daily = []
        for bucket in buckets:
            if not isinstance(bucket, dict) or not bucket.get("startDate"):
                raise ValueError("Invalid account usage bucket")
            tokens = bucket.get("tokens")
            if type(tokens) is not int or tokens < 0:
                raise ValueError("Account usage bucket is missing a valid token count")
            daily.append({"date": str(bucket["startDate"]), "tokens": tokens})
        return {"status": "ok", "daily_buckets": daily}

    def observe(self, account, *, force=False):
        from management_portal.execution.providers.codex_app_server_client import client_for_socket
        from ..providers.codex.quota import credits, quota_sample, rate_limit_windows
        from .observation import quota_preflight
        with quota_preflight():
            route = self.registry.get(account.route_id)
        if getattr(route, "kind", "") == "api_profile":
            # Rate-limit windows belong to ChatGPT plans; an API key's spend is its balance.
            return {"status": "ok", "rate_limits": []}
        with quota_preflight():
            client = client_for_socket(route.socket_path)
        from .observation import cancelled, check_cancelled
        check_cancelled()
        payload = client.request("account/rateLimits/read", {}, timeout=15.0, cancellation_requested=cancelled)
        sample = quota_sample(payload, observed_at=time.time())
        credit_sample = credits(payload)
        if credit_sample is not None:
            credit_sample.update(observed_at=sample["observed_at"], stale=False)
        return {"status": "ok", "quota": sample, "credits": credit_sample,
                "refresh_cards": reset_cards(payload, observed_at=sample['observed_at']),
                "rate_limits": rate_limit_windows(payload, observed_at=sample['observed_at'])}


class ClaudeAccounts:
    provider = "claude"

    @staticmethod
    def read_subscription_profile(account, accounts):
        from .login import login_command, login_environment
        from .observation import login_status
        result = login_status(login_command('claude', status=True),
                              env=login_environment('claude', account.account_id))
        data = json.loads(result.stdout)
        return tier_sample({'id': data.get('planTier'), 'name': data.get('planTier') or data.get('subscriptionType')},
                           source='claude.auth/status')

    def __init__(self, registry=None, *, account_registry=None, provider_registry=None):
        from ..providers.claude.reset_cards import shared_reset_cards
        self.reset_cards = shared_reset_cards
        from .registrations import registrations
        self.entries = {row["account_id"]: row for row in registrations("claude")}

    def accounts(self):
        return tuple(ExecutionAccount(row["account_id"], self.provider, row["route_id"], f"account:{row['account_id']}",
                                      row["max_concurrency"], "reserve" if row["kind"] == "subscription_login" else "none",
                                      billing_account_id=row["config"].get("api_id", ""), kind=row["kind"],
                                      # Historical native usage used the vendor
                                      # before subscriptions moved to registrations.
                                      usage_aliases=(("anthropic", row["account_id"]),)
                                      if row["kind"] == "subscription_login" else ()) for row in self.entries.values())

    def resolve(self, route_id, options, *, bound=False):
        profile = str(options.get("provider_profile") or route_id or DECLARATIONS[self.provider].unqualified_route())
        if route_id and route_id != profile:
            raise ValueError("Account changes require a session migration")
        try:
            return next(account for account in self.accounts() if account.route_id == profile)
        except StopIteration:
            raise ValueError(f"unknown Execution account route: {profile}") from None

    def route_options(self, account, options):
        return {**options, "provider_profile": account.route_id}

    def catalog(self, account):
        from management_portal.execution.providers.claude_provider_catalog import catalog
        return {**catalog(account.route_id), "account_id": account.account_id}

    # Turn events reach the native daemon's cache without a quota query, so the
    # monitor may read that cache between real reads (passive=True).
    # Only a daemon that answered native_refresh_optional on a real read is
    # read passively: an older daemon would start /usage on every cache read.
    _passive_routes: set = set()

    def observes_passively(self, account):
        return account.route_id in self._passive_routes

    def observe(self, account, *, force=False, passive=False):
        from management_portal.execution.providers.claude_code_client import shared_client
        if account.quota_policy == "none":
            return {"status": "ok", "rate_limits": []}
        client = shared_client(account.route_id)
        # During a rolling upgrade older daemons can reject a genuine
        # partial /usage response. Use the installed account CLI for this
        # admitted read; do not also ask the daemon to query the provider.
        health = getattr(client, "health", None)
        version = health().get("component_versions") if health and not passive else None
        revision = version.get("revision") if isinstance(version, dict) else None
        if type(revision) is int and revision < 13 and not passive:
            from management_common.code_environment import selected_provider_entry
            from management_common.instance.manifest import load
            from ..providers.updates import ClaudeRuntime, venv_python
            from .observation import login_status
            runtime = ClaudeRuntime()
            package = selected_provider_entry(load(), "claude-account@" + account.route_id,
                                              "claude_app_server_current")
            sdk = runtime.selected_sdk(package)
            script = Path(__file__).resolve().parents[3] / "scripts/read_claude_account_windows.py"
            result = login_status([str(venv_python(sdk)), "-I", str(script), account.route_id],
                                  env=os.environ.copy(), timeout=195)
            if result.returncode:
                raise ValueError("Claude 用量查询失败")
            snapshot = json.loads(result.stdout)
        else:
            snapshot = (client.account_usage(account.route_id, native_refresh=False) if passive
                        else client.account_usage(account.route_id, force_refresh=force))
        if not passive:
            (ClaudeAccounts._passive_routes.add if snapshot.get("native_refresh_optional") is True
             else ClaudeAccounts._passive_routes.discard)(account.route_id)
        from .observation import check_cancelled
        check_cancelled()
        error_code = snapshot.get("quota_error_code", "")
        error = snapshot.get("quota_error", "")
        login_observation, login_observed_at = None, None
        if error_code == "provider_authentication_failed":
            login_observation = "login_expired"
            login_observed_at = snapshot.get("quota_error_observed_at")
        elif error and not passive:
            # /usage can return local token totals even when logged out. Missing
            # quota rows alone say nothing about auth; ask the native login owner.
            from .login import now, provider_logged_in
            started = now().isoformat()
            try:
                logged_in = provider_logged_in("claude", account.account_id)
            except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
                logged_in = None
            if logged_in is False:
                error_code, error = "provider_authentication_failed", "Claude 登录凭据失效，请重新登录"
            if logged_in is not None:
                login_observation = "logged_in" if logged_in else "login_expired"
                login_observed_at = started
        windows = snapshot.get("rate_limits") or []
        cards = self.reset_cards.sample(self.entries[account.account_id]['config']['account_dir'], snapshot)
        if not error and snapshot.get("quota_status") == "available":
            login_observation = "logged_in"
            login_observed_at = min((w["observed_at"] for w in windows if w.get("observed_at")), default=None)
        from management_portal.execution.providers.claude_account_usage import WINDOWS as CLAUDE_WINDOWS
        found = {window["id"] for window in windows}
        windows = [*windows, *({"id": key, "remaining_percent": None, "stale": False} for key in ("five_hour", "seven_day") if key not in found)]
        # Labels follow the window id here, so renaming one never waits for a
        # native Claude service restart.
        windows = [{**window, "label": CLAUDE_WINDOWS.get(window["id"], window.get("label") or window["id"]),
                    "quota_group": "claude" if window["id"] in ACCOUNT_WIDE_CLAUDE_WINDOWS else window["id"]} for window in windows]
        # Model pools (Fable, Opus, Sonnet) limit one model, not the account:
        # only the 5 hour and weekly windows decide whether the account can run.
        account_wide = [window for window in windows if window["id"] in ACCOUNT_WIDE_CLAUDE_WINDOWS]
        known = [window for window in account_wide if isinstance(window.get("remaining_percent"), (int, float)) and not window.get("stale")]
        remaining = min((window["remaining_percent"] for window in known), default=None)
        return {"status": snapshot.get("quota_status", "unknown"),
                "login_observation": login_observation, "login_observed_at": login_observed_at,
                "error_code": error_code,
                "error": error, "refreshing": bool(snapshot.get("quota_refreshing")),
                "rate_limits": windows, "refresh_cards": cards,
                "quota": {"observed_at": min((w.get("observed_at_unix", 0) for w in known), default=0), "max_age_seconds": 300,
                          "valid_until": min((w.get("fresh_until", 0) for w in known), default=0),
                          "status": "available" if remaining is not None and len(known) == len(account_wide) else "unknown",
                          "complete": remaining is not None and len(known) == len(account_wide),
                          "remaining_percent": remaining,
                          "windows": [{"window": w["id"], "remaining_percent": w["remaining_percent"], "resets_at": w.get("resets_at")} for w in known]}}


class ApiProfileAccounts:
    """One registered completion profile using the common scheduler policy."""

    def __init__(self, entry, registration=None):
        self.provider = entry["id"]
        self.entry = entry
        if registration is None:
            from .registrations import registration as read_registration
            registration = read_registration(entry["id"])
        self.registration = registration

    def accounts(self):
        if not self.registration:
            return ()
        return (ExecutionAccount(self.registration["account_id"], self.provider, "", f"account:{self.registration['account_id']}",
                                 self.registration["max_concurrency"],
                                 billing_account_id=self.provider),)

    def resolve(self, route_id, options, *, bound=False):
        if route_id:
            raise ValueError("API completion accounts do not have native session routes")
        return self.accounts()[0]

    def catalog(self, account):
        # The advanced model list is optional; the registered default is still
        # a declared model and must be selectable in Resident Settings.
        models = AIProviderRegistry.harness_models(self.entry)
        default = str(self.entry.get("default_model") or "")
        return {"models": models, "default_model": default, "efforts_by_model": {},
                "default_efforts_by_model": {}, "service_tiers_by_model": {}}

    def observe(self, account, *, force=False):
        return {"status": "ok", "rate_limits": []}


def kimi_profile(payload):
    info = payload.get('userInfo') or {} if payload.get('kind') == 'ok' else {}
    level = info.get('userLevel')
    result = tier_sample({'id': str(level) if type(level) is int else '',
                          'name': info.get('userLevelName')}, source='kimi.oauth/userinfo')
    if info.get('region') in ('REGION_CN', 'REGION_OVERSEA'):
        result['region'] = info['region']
    return result


class KimiAccounts:
    provider = "kimi"

    @staticmethod
    def read_subscription_profile(account, accounts):
        from management_portal.execution.providers.kimi_account_runtime import client_for_route
        # Startup may be collecting all accounts concurrently. Allow the
        # existing server's readiness probe the normal account-read budget.
        return kimi_profile(client_for_route(account.route_id, for_control=True, probe_timeout=15)._request('GET', 'oauth/userinfo'))

    def __init__(self, **kwargs):
        from .registrations import registrations
        self.entries = registrations("kimi")

    def accounts(self):
        from management_portal.execution.providers.kimi_code_server import provider_profile_id
        profile = provider_profile_id()
        return tuple(ExecutionAccount(row["account_id"], self.provider, row["route_id"], f"account:{row['account_id']}",
                                      row["max_concurrency"], quota_policy=("reserve" if row["kind"] == "subscription_login" else "none"),
                                      billing_account_id=("" if row["kind"] == "subscription_login"
                                          else row["config"].get("api_id", profile)),
                                      kind=row["kind"]) for row in self.entries)

    def resolve(self, route_id, options, *, bound=False):
        route_id = route_id or str(options.get("provider_profile") or "")
        for account in self.accounts():
            if route_id in {account.account_id, account.route_id}:
                return account
        raise ValueError("Unknown Kimi account route")

    def route_options(self, account, options):
        return {**options, "provider_profile": account.route_id}

    def catalog(self, account):
        from management_portal.execution.providers.kimi_provider_catalog import catalog
        return catalog(next(row for row in self.entries if row["account_id"] == account.account_id))

    def observe(self, account, *, force=False):
        if account.kind != "subscription_login":
            return {"status": "ok", "rate_limits": []}
        from management_portal.execution.providers.kimi_account_runtime import client_for_route
        from ..providers.kimi.account_usage import observe
        from .observation import quota_preflight
        # Ensure the account host without creating a model session. Native auth
        # remains authoritative; process availability is not a login observation.
        with quota_preflight():
            client = client_for_route(account.route_id, for_control=True)
        return observe(client)


class ConfiguredAccounts:
    """Default account adapter for a backend with a declarative route catalog."""
    def __init__(self, definition, *, tolerate_unavailable=False):
        self.definition = definition
        self.provider = definition.provider
        from .registrations import registrations
        try:
            self._routes = registrations(self.provider)
        except Exception:
            if not tolerate_unavailable:
                raise
            self._routes = []

    def accounts(self):
        return tuple(ExecutionAccount(row["account_id"], self.provider, row["route_id"],
                                      f"account:{row['account_id']}", row["max_concurrency"],
                                      billing_account_id=row["config"].get("api_id", ""), kind=row["kind"]) for row in self._routes)

    def resolve(self, route_id, options, *, bound=False):
        route_id = route_id or str(options.get("provider_profile") or self.definition.default_route)
        for account in self.accounts():
            if route_id in {account.route_id, account.account_id}:
                return account
        raise ValueError(f"unknown Execution account route: {route_id}")

    def route_options(self, account, options):
        return {**options, "provider_profile": account.route_id}

    def catalog(self, account):
        return {**self.definition.catalog(account.route_id), "account_id": account.account_id}

    def observe(self, account, *, force=False):
        return {"status": "ok", "rate_limits": []}


class AntigravityAccounts(ConfiguredAccounts):
    """Native authentication and the read-only ACP quota command."""

    def catalog(self, account):
        from ..providers.antigravity_accounts import catalog
        return {"models": [], "expires_at": 0, **catalog(account.route_id), "account_id": account.account_id}

    @staticmethod
    def read_subscription_profile(account, accounts):
        from management_portal.execution.providers.antigravity_accounts import read_subscription
        return read_subscription(account.route_id)

    def __init__(self, **kwargs):
        super().__init__(DECLARATIONS["antigravity"])

    def observe(self, account, *, force=False):
        from management_portal.execution.providers.antigravity_accounts import observe_account
        return observe_account(account.account_id)
