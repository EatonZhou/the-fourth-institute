"""Execution account identity and adapter contract."""
from dataclasses import dataclass
from typing import Any, Protocol

from management_common.operation.errors import OperationError
from management_common.account_concurrency import DEFAULT_ACCOUNT_CONCURRENCY


class DefaultAccountUnavailable(ValueError):
    """No eligible automatic account is currently available for a valid provider."""


class AccountChoiceRequired(OperationError, DefaultAccountUnavailable):
    """The account must be selected before the input can run."""

    error_code = code = "execution_account_required"
    error_details = {"retryable": False}
    http_status = 400
    commit_state = "not_committed"

    def __init__(self, message: str):
        super().__init__(message, details=self.error_details)


class AccountLoginRequired(ValueError):
    """The native account is signed out or its authorization has expired."""


@dataclass(frozen=True)
class ExecutionAccount:
    account_id: str
    provider: str
    route_id: str
    capacity_key: str
    max_concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY
    quota_policy: str = "none"
    aliases: tuple[str, ...] = ()
    billing_account_id: str = ""
    usage_aliases: tuple[tuple[str, str], ...] = ()
    # The registration kind (subscription_login, api_profile, service).
    kind: str = ""

    @property
    def quota_enabled(self) -> bool:
        return self.quota_policy == "reserve" or bool(self.billing_account_id)


class AccountAdapter(Protocol):
    provider: str

    def accounts(self) -> tuple[ExecutionAccount, ...]: ...
    def resolve(self, route_id: str, options: dict[str, Any], *, bound: bool = False) -> ExecutionAccount: ...
    def observe(self, account: ExecutionAccount, *, force: bool = False) -> dict[str, Any]: ...
    def catalog(self, account: ExecutionAccount) -> dict[str, Any]: ...
