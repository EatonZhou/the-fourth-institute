"""Deferred writes owned by Execution and account login."""
from management_common.tasks import store as task_store
from management_common.tasks import runtime as task_runtime
from datetime import timedelta

from management_common.clock import utc_now
from management_common.file.lock import try_lock_descriptor

LOGIN = "execution.after_login"
BIND = "execution.failed_session_binding"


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
    from .accounts.login_environment import _login_profile
    _login_profile(provider).hook("after_login")(session["account_id"], store)
    with store.connection() as connection:
        connection.execute("UPDATE login_states SET hook_state='completed' "
                           "WHERE account_id=%s AND started_at=%s AND hook_state='pending'",
                           (session["account_id"], session["started_at"]))


def run_login(task_id, payload):
    from .accounts.login_store import login_store, _session_paths
    from .accounts.registrations import registration
    account_id = payload["account_id"]
    store = login_store()
    with _session_paths(account_id)[0].open("a+") as lock:
        if not try_lock_descriptor(lock.fileno()):
            return 1
        row = store.get(account_id)
        if not row or row["started_at"] != payload["started_at"] or row["hook_state"] != "pending":
            return
        account = registration(account_id)
        if not account or not account["enabled"] or account["provider"] != payload["provider"]:
            expire_login(task_id, payload, "account no longer available")
            return
        finish_login_hook(store, row, payload["provider"])


def expire_login(task_id, payload, reason):
    from .accounts.login_store import login_store
    with login_store().connection() as connection:
        connection.execute("UPDATE login_states SET hook_state='failed',error=%s "
                           "WHERE account_id=%s AND started_at=%s AND hook_state='pending'",
                           ("登录后的账号刷新未完成：" + reason, payload["account_id"], payload["started_at"]))


def enqueue_binding(connection, execution_id, request, checkpoint):
    from .contracts import ExecutionRequest
    from .session.manager import _replacement
    binding = request["session"]["binding_id"]
    observation = checkpoint["pending_session_binding"]
    payload = {
        "binding_id": binding, "provider": request["provider"],
        "backend_session_id": checkpoint["backend_session_id"],
        "backend_route_id": checkpoint["backend_route_id"],
        "context_injection_count": observation.get("context_injection_count", 0),
        "context_fingerprint": observation.get("context_fingerprint", ""),
        "context_injected_at": observation.get("context_injected_at", ""),
        "harness_tool_names": list(observation.get("harness_tool_names") or []),
    }
    reset = _replacement(ExecutionRequest.from_payload(request))
    if reset:
        payload["previous"] = {"backend_session_id": reset["session_id"], "backend_route_id": reset["route"]}
    task_store.enqueue(connection, kind=BIND, task_id=execution_id, payload=payload,
                           subject=execution_id, actor=request["actor"],
                           deadline_at=utc_now() + timedelta(hours=1))
    connection.execute("UPDATE executions SET result_json=result_json || jsonb_build_object("
                       "'session_binding','pending','backend_session_id',%s::text,'backend_route_id',%s::text) "
                       "WHERE execution_id=%s", (payload["backend_session_id"], payload["backend_route_id"], execution_id))


def _binding_outcome(connection, execution_id, state):
    from management_common.portal.database import _database_schema
    schema = _database_schema("execution_runtime")
    connection.execute(f'UPDATE "{schema}".executions SET result_json=jsonb_set(result_json,'
                       "'{session_binding}',to_jsonb(%s::text)) WHERE execution_id=%s "
                       "AND result_json->>'session_binding'='pending'", (state, execution_id))


def run_binding(task_id, payload):
    from .session.manager import SessionManager
    from .agent_data.data_sessions import _lock_bindings
    manager = SessionManager()
    binding = payload["binding_id"]
    fields = {key: value for key, value in payload.items() if key not in {"binding_id", "previous"}}
    with manager.agent_data.database.transaction() as connection:
        from management_common.portal.database import _database_schema
        schema = _database_schema("execution_runtime")
        if not connection.execute(f'SELECT 1 FROM "{schema}".executions WHERE execution_id=%s '
                                  "AND result_json->>'session_binding'='pending' FOR UPDATE", (task_id,)).fetchone():
            return
        _lock_bindings(connection, binding)
        current = manager.provider_binding(binding)
        previous = payload.get("previous")
        if current and all(current[key] == fields[key] for key in ("provider", "backend_route_id", "backend_session_id")):
            outcome = "completed"
        elif previous and current and current["provider"] == fields["provider"] and all(
            current[key] == value for key, value in previous.items()
        ):
            prepared = f"replacement:{task_id}"
            manager.bind_session(prepared, **fields)
            manager.replace_session(binding, prepared, expected_binding=current)
            outcome = "completed"
        elif not current and not previous:
            outcome = "completed" if manager.bind_session(binding, **fields) else "closed"
        else:
            outcome = "superseded"
        _binding_outcome(connection, task_id, outcome)


def expire_binding(task_id, payload, reason):
    from .agent_data.data_store import get_agent_data_store
    with get_agent_data_store().database.transaction() as connection:
        _binding_outcome(connection, task_id, "failed")


def register_handlers():
    task_runtime.register(LOGIN, run_login, expire_login)
    task_runtime.register(BIND, run_binding, expire_binding)
