"""Kimi owns device authorization and credentials in its per-account server."""
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit

from management_common.background_observation import BackgroundObservation
from management_common.file.lock import try_lock_descriptor
from management_portal.hatg.contracts import InstructionError
from management_portal.execution.providers.kimi_account_runtime import client_for_route
from ...accounts.login_store import ACTIVE, _session_paths, login_store, now
from ..declarations import KIMI_LOGIN_SCHEMA


def logged_in(account_id):
    from ...accounts.registrations import registration
    row = registration(account_id)
    auth = client_for_route(row["route_id"])._request("GET", "auth")
    return (auth.get("managed_provider") or {}).get("status") == "authenticated"


@contextmanager
def _lock(account_id):
    path, _ = _session_paths(account_id)
    with path.open("a+") as stream:
        if not try_lock_descriptor(stream.fileno()):
            raise InstructionError("instruction.conflict", "登录状态正在更新，请稍后重试", retryable=True)
        yield


REGIONS = tuple({"id": item["const"], "label": item["title"]}
                for item in KIMI_LOGIN_SCHEMA["properties"]["region"]["oneOf"])


def _flow_region(flow):
    host = urlsplit(flow.get("verification_uri_complete") or flow.get("verification_uri")
                    or flow.get("verification_url") or "").hostname
    return {"www.kimi.com": "mainland-cn", "kimi.com": "mainland-cn",
            "www.kimi.ai": "global", "kimi.ai": "global"}.get(host)


def login(row, action, *, region=None, started_at=None):
    if region is not None and region not in {item["id"] for item in REGIONS}:
        raise InstructionError("instruction.invalid_arguments", "不支持的 Kimi 登录区域")
    account_id = row["account_id"]
    with _lock(account_id):
        store = login_store()
        session = store.get(account_id)
        if started_at is not None and (not session or session["started_at"] != started_at or session["state"] not in ACTIVE):
            return
        client = client_for_route(row["route_id"])
        flow = client._request("GET", "oauth/login") or {}
        if action == "cancel":
            client._request("DELETE", "oauth/login")
            if session:
                store.transition(session, "failed", error="登录已取消")
        else:
            start = action == "open" and (flow.get("status") != "pending"
                                          or region is not None and _flow_region(flow) != region)
            if start:
                # The native server replaces its pending flow atomically. Never
                # rewrite a verification URL: the device code belongs to its region.
                flow = client._request("POST", "oauth/login", {"region": region} if region else {})
            if action == "open" and (start or not session or session["state"] not in ACTIVE):
                expires = datetime.fromisoformat(flow["expires_at"].replace("Z", "+00:00")) if flow.get("expires_at") else None
                seconds = max(1, min(1800, int((expires - now()).total_seconds()))) if expires else 900
                session = store.begin(account_id, expires_seconds=seconds)
            if session and session["state"] in ACTIVE:
                state = flow.get("status")
                if state == "pending":
                    url = flow.get("verification_uri_complete") or flow.get("verification_uri", "")
                    parsed = urlsplit(url)
                    if parsed.scheme != "https" or parsed.hostname not in {"www.kimi.com", "www.kimi.ai", "kimi.com", "kimi.ai"}:
                        raise ValueError("Kimi returned an invalid device authorization URL")
                    store.transition(session, "awaiting_user", url=url, code=flow.get("user_code", ""))
                elif state == "authenticated":
                    store.transition(session, "succeeded")
                elif state in {"denied", "expired", "cancelled"}:
                    store.transition(session, "expired" if state == "expired" else "failed", error="Kimi 登录未完成，请重新授权")
        auth = client._request("GET", "auth")
        state = (auth.get("managed_provider") or {}).get("status")
        store.observe(account_id, "logged_in" if state == "authenticated" else
                      "login_expired" if state in {"expired", "revoked"} else "logged_out")
        session = store.get(account_id)
        return {"session": {**session, "requires_code_input": False} if session else None,
                "login_state": store.login_state(account_id),
                "login_options": {"regions": list(REGIONS),
                                  "region": _flow_region(flow) or _flow_region(session or {}) or "mainland-cn"}}


_observations = BackgroundObservation("kimi-login-observation", ttl=1)


def _observe(row, started_at):
    login(row, "get", started_at=started_at)
    # Verification codes and links belong only to the current login store row.


def account_login(row, action, *, options=None):
    if action == "get":
        account_id = row["account_id"]
        snapshot = login_store().login_snapshot(account_id)
        session = snapshot["session"]
        if session and session["state"] in ACTIVE:
            started = session["started_at"]
            _observations.read((account_id, started), lambda: _observe(row, started),
                               cold=None, failed=None)
        return {**snapshot, "option_values": {"region": _flow_region(session or {}) or "mainland-cn"}}
    result = login(row, action, region=(options or {}).get("region"))
    values = result.pop("login_options")
    return {**result, "option_values": {"region": values["region"]}}
