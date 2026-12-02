"""Account hosting operations."""
from .paths import (
    validate_account_id as validate_account_id,
    account_home as account_home,
    codex_socket_path as codex_socket_path,
    ensure_account_home as ensure_account_home,
    remove_account_runtime as remove_account_runtime,
    write_secret_file as write_secret_file,
)

# The service control plane owns unit installation and systemctl operations.
def start_codex_instance(account_id: str) -> dict:
    from management_portal.execution.providers.unit_control import start_codex_instance as start
    return start(account_id)


def stop_codex_instance(account_id: str) -> dict:
    from management_portal.execution.providers.unit_control import stop_codex_instance as stop
    return stop(account_id)


def remove_codex_instance(account_id: str) -> None:
    from management_portal.execution.providers.unit_control import remove_codex_instance as remove
    remove(account_id)


def codex_instance_state(account_id: str) -> dict:
    from management_portal.execution.providers.unit_control import codex_instance_state as state
    return state(account_id)
