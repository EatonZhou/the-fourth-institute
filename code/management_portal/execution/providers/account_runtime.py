"""Provider policy for one registered identity. Planning never touches the host."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class AccountChange:
    """The owner checks admission, writes once, then releases old before preparing new."""

    requires_idle: bool = False
    release: Callable[[dict], None] | None = None
    prepare: Callable[[dict], None] | None = None


class AccountRuntime:
    """No per-account service. A shared daemon belongs to its own service owner."""

    def has_home(self, row):
        return row["kind"] == "subscription_login"

    def host_fields(self, row):
        from ..accounts.hosting import account_home
        return {"home_path": str(account_home(row["provider"], row["account_id"]))}

    def change(self, previous, current, *, directory_changed=False, api_changed=False):
        return AccountChange()

    def remove(self, row):
        pass

    def affected_by_api(self, fields, secret_changed):
        return False

    def refresh(self, rows):
        pass


NO_ACCOUNT_PROCESS = AccountRuntime()


class CodexRuntime(AccountRuntime):
    def has_home(self, row):
        return True

    def host_fields(self, row):
        from ..accounts.hosting import codex_socket_path
        return {**super().host_fields(row), "socket_path": str(codex_socket_path(row["account_id"]))}

    def change(self, previous, current, *, directory_changed=False, api_changed=False):
        if api_changed:
            return AccountChange(requires_idle=True, prepare=self.refresh_one)
        activating = current["enabled"] and (not previous or not previous["enabled"] or directory_changed)
        prepare = None
        if activating:
            prepare = self.start if previous and current["kind"] == "subscription_login" else self.prepare
        return AccountChange(release=self.stop if directory_changed else None, prepare=prepare)

    def stop(self, row):
        from ..accounts.hosting import stop_codex_instance
        stop_codex_instance(row["account_id"])

    def start(self, row):
        from ..accounts.hosting import start_codex_instance
        start_codex_instance(row["account_id"])

    def prepare(self, row):
        from .updates import runtime_available
        if runtime_available(row["provider"]):
            if row["kind"] == "api_profile":
                from .codex.api_accounts import prepare
                prepare(row)
            self.start(row)

    def remove(self, row):
        from ..accounts.hosting import remove_codex_instance
        remove_codex_instance(row["account_id"])

    def affected_by_api(self, fields, secret_changed):
        from .codex.api_accounts import CONFIGURED_FIELDS
        return secret_changed or bool(fields & CONFIGURED_FIELDS)

    def refresh_one(self, row):
        self.refresh([row])

    def refresh(self, rows):
        from .codex.api_accounts import refresh
        refresh(rows)


class KimiRuntime(AccountRuntime):
    def change(self, previous, current, *, directory_changed=False, api_changed=False):
        # Private servers start on demand, using the newly registered home.
        return AccountChange(release=self.remove if directory_changed else None)

    def remove(self, row):
        if row["kind"] != "service":
            from .kimi_account_runtime import remove_account
            remove_account(row)


class AntigravityRuntime(AccountRuntime):
    def remove(self, row):
        from .service_units import antigravity_account_service
        antigravity_account_service(row["account_id"], action="remove")


# Runtime implementations depend on the host. Reading a registration must not
# load those implementations or the clients they manage.
ACCOUNT_RUNTIMES = {
    "antigravity": AntigravityRuntime(),
    "codex": CodexRuntime(),
    "kimi": KimiRuntime(),
}


def account_runtime(provider: str) -> AccountRuntime:
    return ACCOUNT_RUNTIMES.get(provider, NO_ACCOUNT_PROCESS)
