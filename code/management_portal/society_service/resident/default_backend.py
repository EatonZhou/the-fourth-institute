"""Resolve intent before first admission; a live session keeps its binding."""
from management_portal.execution.accounts import registrations as account_registrations
from management_portal.execution.accounts.registrations import role_configuration
from management_portal.execution.accounts.accounts import DefaultAccountUnavailable
from management_portal.hatg.contracts import InstructionError
from management_portal.execution.providers.catalog import AGENT_PROVIDERS


class AccountChoiceRequired(DefaultAccountUnavailable):
    """No account or named role was configured for this input."""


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
    settings = record.get("execution_settings") or {}
    if "account_selection" in settings:
        return settings["account_selection"]
    # Existing explicitly configured Residents stay fixed. Roles are the only
    # provenance that authorizes the site's automatic account policy.
    if settings.get("backend_role"):
        try:
            role = account_registrations.resolve_role(settings["backend_role"])
        except InstructionError as error:
            if error.details.get("reason") == "backend_role.not_configured":
                return "fixed"  # A removed role cannot authorize changing accounts.
            raise
        return role["account_selection"]
    return "fixed"


def selection_priority(record):
    """The role owns the site's ordered backend policy, shared by admission and recovery."""
    name = (record.get("execution_settings") or {}).get("backend_role")
    if not name:
        return []
    try:
        role = account_registrations.resolve_role(name)
    except InstructionError as error:
        if error.details.get("reason") == "backend_role.not_configured":
            return []
        raise
    return list(role.get("backend_priority") or [])


def _needs_account_route(record):
    if record.get("backend_route_id"):
        return False
    definition = AGENT_PROVIDERS.declaration(record.get("backend"))
    return not (definition and definition.implicit_account_route)


def awaits_account_choice(record):
    return (record.get("backend") not in (None, "")
            and _needs_account_route(record)
            and (record.get("execution_settings") or {}).get("backend_role") in (None, "", "default"))


def has_session_binding(binding):
    return any(binding.get(key) for key in ("backend_route_id", "backend_session_id", "provider_session_ref"))


def selection_default(account):
    definition = AGENT_PROVIDERS.declaration(account.get("provider", ""))
    if definition and definition.session_model_default:
        return ""
    return (account.get("selection_catalog") or {}).get("default_model", "")


def configuration(record, binding):
    if has_session_binding(binding):
        return None
    settings = record.get("execution_settings") or {}
    configured = None
    if _needs_account_route(record):
        name = settings.get("backend_role")
        if awaits_account_choice(record) or not name:
            raise AccountChoiceRequired("尚未选择执行账号")
        try:
            configured = role_configuration(name)
        except InstructionError as error:
            if error.details.get("reason") == "backend_role.not_configured":
                raise AccountChoiceRequired("指定的后端角色尚未配置执行账号") from error
            raise
    if configured is None:
        if selection_mode(record) != "auto":
            return None
        configured = {"backend": record["backend"], "backend_route_id": record.get("backend_route_id", ""),
                      "runtime_settings": {**settings, "account_selection": "auto"}}
    if configured["runtime_settings"].get("account_selection") == "auto":
        from management_portal.execution.accounts.selection import select, observations, priority_candidates, compatible
        from management_portal.execution.accounts.registrations import registrations
        backend = configured["backend"]
        # A role is explicit authority to choose across backend kinds. A
        # Resident configured with its own provider/model only opts into
        # selecting a compatible account, not the site's default backend.
        priority = selection_priority(record) if configured["runtime_settings"].get("backend_role") else []
        # Without an Agent order, direct completion needs no native account observation.
        if backend == "provider_api" and not priority:
            return configured
        runtime = configured["runtime_settings"]
        from management_portal.execution.accounts.backends import usable
        # Automatic selection only considers accounts whose AI backend this Resident may use.
        samples = observations()
        if record.get("resident_id"):
            samples = usable(record["resident_id"], samples)
        source = next((r for r in registrations(backend) if r["route_id"] == configured["backend_route_id"]), {})
        sample = next((a for a in samples if a["account_id"] == source.get("account_id")), {})
        model = runtime.get("model") or selection_default(sample)
        if priority:
            ordered = priority_candidates(samples, priority, source=source, model=model,
                                          effort=runtime.get("reasoning_effort", ""))
            if not ordered:
                raise DefaultAccountUnavailable("No enabled compatible backend in the configured order is available")
            chosen = ordered[0]
            if not model or not compatible(chosen, source):
                model = selection_default(chosen)
                runtime.pop("reasoning_effort", None)
            configured.update(backend=chosen["provider"], backend_route_id=chosen["backend_route_id"])
            runtime.update(model=model, account_selection="auto")
            return configured
        row = select(backend, anchor=source.get("account_id", ""), model=model,
                     effort=runtime.get("reasoning_effort", ""), accounts=samples)
        configured["backend_route_id"] = row["route_id"]
        runtime.update(model=model, account_selection="auto")
    return configured
