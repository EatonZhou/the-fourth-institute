"""Direct context reads to the test's Skills and Lineages area paths."""
from management_portal.society_service.shared import agent_context_selection


def select_context_areas(monkeypatch, **areas):
    portal_path = agent_context_selection.portal_path

    def selected(area):
        if area in areas:
            return areas[area]
        return portal_path(area)

    monkeypatch.setattr(agent_context_selection, "portal_path", selected)
