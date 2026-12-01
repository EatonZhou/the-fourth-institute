import pytest


@pytest.fixture(autouse=True)
def moonshot_translation_registration(monkeypatch):
    """The Moonshot translation API is the registration named in the site settings."""
    monkeypatch.setattr("management_portal.features.paper.translation_kimi_api.api_id", lambda: "kimi_primary")
