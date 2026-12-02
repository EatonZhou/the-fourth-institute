"""Codex native media depends on the registered billing route."""

def api_registration(route):
    """The api_profile registration behind a Codex route, ``None`` for a subscription."""
    from ...accounts.registration_store import registrations
    key = str(route or "").strip().lower()
    return next((row for row in registrations("codex") if row["kind"] == "api_profile"
                 and key in (row["route_id"], row["account_id"])), None) if key else None


def route_takes_images(route):
    return api_registration(route) is None
