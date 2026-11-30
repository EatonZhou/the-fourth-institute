"""Shared test fixtures for account selection."""



def account(name, remaining=80, **extra):
    return dict(account_id=name, provider="codex", backend_route_id=name, kind="subscription_login",
                enabled=True, login_state="logged_in", max_concurrency=2, active_count=0,
                quota_reserve={"status": "available", "fresh": True, "remaining": remaining,
                               "used_up": remaining <= 0,
                               "windows": [{"remaining_percent": remaining}, {"remaining_percent": 100}]},
                selection_catalog={"fresh": True, "models": ["model"], "efforts_by_model": {"model": ["high"]}}, **extra)


def api_account(name="custom", *, provider="codex", api_id="custom-api"):
    row = account(name)
    row.update(provider=provider, kind="api_profile", billing_account_id=api_id,
               status="ok", login_state="not_applicable",
               balance={"status": "not_supported"},
               quota_reserve={"status": "available", "fresh": False, "remaining": None,
                              "used_up": False, "automatic_paused": False,
                              "close_threshold": {"metric": "balance", "value": 0, "supported": False}})
    row["selection_catalog"]["default_model"] = "model"
    return row
