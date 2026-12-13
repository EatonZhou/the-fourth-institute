"""Enqueue and complete the provider refresh tied to one successful login."""
from datetime import timedelta

from management_common.clock import utc_now
from management_common.tasks import store as task_store
from .login_environment import _login_profile

LOGIN = "execution.after_login"


def enqueue_login(connection, session, provider):
    account_id = session["account_id"]
    started_at = session["started_at"]
    task_store.enqueue(
        connection, kind=LOGIN, task_id=f"{account_id}:{started_at}",
        subject=account_id,
        payload={"account_id": account_id, "started_at": started_at, "provider": provider},
        deadline_at=utc_now() + timedelta(hours=1),
    )


def finish_login_hook(store, session, provider):
    _login_profile(provider).hook("after_login")(session["account_id"], store)
    with store.connection() as connection:
        connection.execute("UPDATE login_states SET hook_state='completed' "
                           "WHERE account_id=%s AND started_at=%s AND hook_state='pending'",
                           (session["account_id"], session["started_at"]))
