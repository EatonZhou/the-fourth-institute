"""Model choices for an explicit, unbound Resident subscription switch."""
import time

from management_portal.execution.accounts import backends, selection
from management_portal.execution.accounts.types import DefaultAccountUnavailable
from ..domain_ports import execution_port
from .quota_observation import observed_intake


def _choices(resident_id, provider, *, model="", effort=""):
    now = time.time()
    subscriptions = [a for a in selection.observations()
                     if a.get("provider") == provider and a.get("kind") == "subscription_login"
                     and observed_intake(a, now) == "open"]
    return selection.registered_candidates(provider, accounts=backends.usable(resident_id, subscriptions),
                                           model=model, effort=effort)


def _read(provider, registration):
    return execution_port.service().runtime_catalog(backend=provider, account_id=registration["account_id"])


def migration_catalog(account):
    """Validate a cold monitor entry against the existing runtime catalog owner."""
    try:
        native = _read(account["provider"], account)
    except (ValueError, TimeoutError, ConnectionError):
        return {}
    if (native.get("account_id") != account["account_id"]
            or native.get("backend_route_id") != account.get("backend_route_id")
            or native.get("fresh") is False
            or (native.get("expires_at") is not None and native["expires_at"] <= time.time())):
        return {}
    return {**native, "fresh": True}


def catalog(resident_id, provider):
    """Use a full catalog per distinct set of choices, not one live read per login."""
    result = {}
    models = {}
    efforts = {}
    # Start with the broadest observation so a subset plan cannot dictate the default.
    choices = _choices(resident_id, provider)
    for sample, row in sorted(choices, key=lambda p: -len((p[0].get("selection_catalog") or {}).get("models", []))):
        observed = sample.get("selection_catalog") or {}
        if observed.get("fresh") and observed.get("models") and all(
            model in models and set(observed.get("efforts_by_model", {}).get(model, ())) <= set(efforts.get(model, ()))
            for model in observed["models"]
        ):
            continue
        try:
            native = _read(provider, row)
        except ValueError:
            # A single signed-out account must not hide the other subscriptions.
            continue
        if not native.get("models"):
            continue
        if not result:
            result = dict(native)
        for model in native["models"]:
            models.setdefault(model, {})
            for key in ("model_labels", "default_efforts_by_model", "service_tiers_by_model", "input_modalities_by_model"):
                if model in native.get(key, {}):
                    models[model].setdefault(key, native[key][model])
            levels = native.get("efforts_by_model", {}).get(model, [])
            efforts[model] = list(dict.fromkeys([*efforts.get(model, []), *levels]))
    if not models:
        raise DefaultAccountUnavailable("没有可用的订阅模型，请检查账号权限、登录和额度")
    for key in ("model_labels", "default_efforts_by_model", "service_tiers_by_model", "input_modalities_by_model"):
        result[key] = {model: metadata[key] for model, metadata in models.items() if key in metadata}
    return {**result, "models": list(models), "efforts_by_model": efforts}


def route(resident_id, provider, settings):
    """Recheck access and account facts at submission. Never pin the preview's login."""
    model = settings.get("model", "")
    effort = settings.get("reasoning_effort", "")
    tier = settings.get("service_tier", "")
    for sample, row in _choices(resident_id, provider, model=model, effort=effort):
        observed = sample.get("selection_catalog") or {}
        if model and (tier or not observed.get("fresh")):
            try:
                native = _read(provider, row)
            except ValueError:
                continue
            if model not in native["models"] or effort and effort not in native.get("efforts_by_model", {}).get(model, []):
                continue
            tiers = native.get("service_tiers_by_model", {}).get(model, [])
            if tier and tier not in [v.get("id") if isinstance(v, dict) else v for v in tiers]:
                continue
        return row["route_id"]
    raise DefaultAccountUnavailable("没有符合权限、模型和额度要求的订阅账号，请重新选择")
