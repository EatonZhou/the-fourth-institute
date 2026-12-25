"""Provider account operations, login and subscription display contracts."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import import_module
from typing import Any


@dataclass(frozen=True)
class AccountOperation:
    adapter: str
    kinds: tuple[str, ...] = ("subscription_login",)
    schema: dict[str, Any] | None = None
    references: bool = False
    authorization_kind: str = ""
    authorization_hint: str = ""
    authorization_prompt: Callable[[str], tuple[str, str]] | None = None

    def __call__(self, *args, **kwargs):
        module, _, name = self.adapter.rpartition(".")
        return getattr(import_module(module), name)(*args, **kwargs)

    def describe(self) -> dict[str, Any]:
        result: dict[str, Any] = {"kinds": list(self.kinds)}
        if self.schema is not None:
            result["schema"] = self.schema
        if self.references:
            result["references"] = True
        if self.authorization_kind:
            result["authorization_kind"] = self.authorization_kind
        return result


@dataclass(frozen=True)
class LoginProfile:
    """How a Provider's own login program is run and read.

    The login code names no Provider: everything that differs between
    Providers is declared here.  A ``*_hook`` field is ``module.function``.
    """

    # The environment variable naming the account's home for the login program.
    home_env: str = ""
    # Hosts a login URL printed by the program may name.
    hosts: tuple[str, ...] = ()
    # Arguments after the program for a login and for a status query.
    login_args: tuple[str, ...] = ()
    status_args: tuple[str, ...] = ()
    # The program prints a device code to type at the login URL.
    device_code: bool = False
    # The status query prints JSON with a ``loggedIn`` boolean; otherwise exit status 0 means logged in.
    status_json: bool = False
    # Look the program up on PATH when the site names none.
    path_lookup: bool = False
    # Windows npm package that a configured directory holds.
    npm_package: str = ""
    # ``() -> Path | None``: the program in the Provider's managed runtime.
    runtime_binary_hook: str = ""
    # ``() -> dict``: environment added for the login process.
    environment_hook: str = ""
    # ``(account_id, store) -> None``: runs after a login succeeded for an enabled account.
    after_login_hook: str = ""

    def hook(self, name: str):
        path = getattr(self, f"{name}_hook")
        module, _, function = path.rpartition(".")
        return getattr(import_module(module), function)


@dataclass(frozen=True)
class UsageWindow:
    """A native observation or placeholder plus its display instructions."""

    item: dict
    label: str | None = None
    group: str | None = None
    weekly: bool = False
    summary: bool = True
    applicable: bool = True
    full_label: str | None = None


def native_windows(windows, tier):
    return (UsageWindow(item) for item in windows)


@dataclass(frozen=True)
class PriceList:
    currency: str
    prices: dict[str, int]
    source: str
    version: str = "2026-11-14"
    effective_at: int = int(datetime(2026, 11, 14, tzinfo=timezone.utc).timestamp())
    expires_at: int | None = None


@dataclass(frozen=True)
class SubscriptionUsage:
    """Display policy only. No provider calls, billing or scheduling decisions."""

    windows: Callable[[list[dict], dict], Iterable[UsageWindow]] = native_windows
    keep_unreserved_readings: bool = False
    show_refresh_cards: bool = False
    show_tier_id: bool = True
    prices: dict[str, PriceList] = field(default_factory=dict)
    default_region: str | None = "global"
    price_tier_fields: tuple[str, ...] = ("id", "name")
