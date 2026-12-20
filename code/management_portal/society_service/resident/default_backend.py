"""Resolve intent before first admission; a live session keeps its binding."""
from management_portal.execution.accounts.types import AccountChoiceRequired, DefaultAccountUnavailable
from management_portal.execution.providers.catalog import AGENT_PROVIDERS


class BackendUseDenied(AccountChoiceRequired):
    """The Resident may not use the AI backend of the account it is set to run on."""


def require_backend_use(record, provider, route_id):
    """A Resident runs only on accounts whose AI backend it may use (decision_09ddd61a51e4)."""
    from management_portal.execution.accounts.backends import may_use

    resident_id = str(record.get("resident_id") or "")
    if not resident_id or not provider:
        return
    try:
        # An empty route names the Provider's own service account where it has one.
        allowed, backend = may_use(resident_id, provider, str(route_id or ""))
    except Exception:  # noqa: BLE001 - this runs before every piece of Resident work
        # Only a decision withholds an account.  A store that cannot be read right now must not
        # stop every Resident on the site; the next piece of work is judged again.
        import logging
        logging.getLogger(__name__).exception("AI backend use could not be judged for %s", resident_id)
        return
    if not allowed:
        raise BackendUseDenied(
            f"这个 Resident 对执行账号所属的 AI 接入 {backend['resource_id']}（{backend.get('title') or backend['key']}）没有使用权；"
            "请该接入的管理者把它加入使用范围，或为这个 Resident 改选其他账号")


def selection_mode(record):
    return (record.get("execution_settings") or {}).get("account_selection", "fixed")


def _needs_account_route(backend, route_id):
    if str(route_id or "").strip():
        return False
    definition = AGENT_PROVIDERS.declaration(backend)
    return not (definition and definition.implicit_account_route)


def awaits_account_choice(record):
    return bool(record.get("backend")) and _needs_account_route(record.get("backend"), record.get("backend_route_id"))


def require_account_route(backend, route_id):
    if _needs_account_route(backend, route_id):
        raise AccountChoiceRequired("尚未选择执行账号")


def selection_options(settings):
    """Only the requested model and effort constrain a new native account choice."""
    return {key: str(settings[key]).strip() for key in ("model", "reasoning_effort") if settings.get(key)}


def has_session_binding(binding):
    return any(binding.get(key) for key in ("backend_route_id", "backend_session_id", "provider_session_ref"))


def selection_default(account):
    definition = AGENT_PROVIDERS.declaration(account.get("provider", ""))
    if definition and definition.session_model_default:
        return ""
    return (account.get("selection_catalog") or {}).get("default_model", "")


def personal_assistant_default(record):
    """Only the built-in workers of a personal Family start without a chosen route."""
    family = record.get("family") or {}
    return bool(
        record.get("personal_owner_id") and family.get("personal_ama_id")
        and record.get("backend") == "codex" and not record.get("backend_route_id")
        and (family.get("role") in {"router", "steward"}
             or record.get("resident_id") == family["personal_ama_id"])
    )


def configuration(record, binding):
    if has_session_binding(binding):
        return None
    personal = personal_assistant_default(record)
    if not personal:
        require_account_route(record.get("backend"), record.get("backend_route_id"))
        if selection_mode(record) != "auto":
            return None
    backend = record["backend"]
    route_id = record.get("backend_route_id", "")
    runtime = dict(record.get("execution_settings") or {})
    if backend != "provider_api":
        from management_portal.execution.accounts.registrations import registrations
        from management_portal.execution.accounts.selection import observations, select

        from management_portal.execution.accounts.backends import usable

        rows = registrations(backend)
        source = next((r for r in rows if r["route_id"] == route_id), None)
        if route_id and source is None:
            raise DefaultAccountUnavailable("The configured account scope no longer exists; waiting for configuration")
        anchor = source["account_id"] if source else ""
        samples = observations()
        if personal:
            import time
            from .quota_account_routes import _observed_intake

            # An unanchored selection uses subscriptions only. Do not bind a new
            # assistant to an account that would immediately close its intake.
            now = time.time()
            samples = usable(record["personal_owner_id"], [
                a for a in samples if a.get("provider") == backend
                and a.get("kind") == "subscription_login" and _observed_intake(a, now) == "open"
            ])
        if record.get("resident_id"):
            samples = usable(record["resident_id"], samples)
        sample = next((a for a in samples if a["account_id"] == anchor), {})
        model = runtime.get("model") or selection_default(sample)
        selected = select(backend, anchor=anchor, model=model,
                          effort=runtime.get("reasoning_effort", ""), accounts=samples, registered_accounts=rows)
        route_id = selected["route_id"]
        runtime["model"] = model
    return {"backend": backend, "backend_route_id": route_id, "runtime_settings": runtime}
