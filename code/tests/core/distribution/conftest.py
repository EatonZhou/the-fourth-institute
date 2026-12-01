import pytest

TEAM = {
    "facade_resident_id": "resident_aaaaaaaaaaaa",
    "responsible_resident_id": "resident_bbbbbbbbbbbb",
    "supervisor_resident_id": "resident_cccccccccccc",
}


@pytest.fixture(autouse=True)
def release_team_settings(monkeypatch):
    """Release runs need the Residents named in the site settings."""
    monkeypatch.setattr("management_portal.distribution.team.read_site_config",
                        lambda: {"deployment": {"distribution": TEAM}})
