"""Knowledge uses the active application Resident in the signed-in archive editor.

:module: workflow.knowledge
"""
from html.parser import HTMLParser

from management_portal.tools import application_targets
from management_portal.web.http_documents import _prepare_knowledge_html


class ArchivePage(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.resident = dict(attrs)["data-archive-resident"]


def test_archive_target_tracks_configuration(monkeypatch):
    target = {}
    def resolve(application):
        assert application == "knowledge_archive"
        assert application_targets.target_field(application) == "resident_id"
        if not target:
            raise application_targets.ApplicationUnconfigured(application)
        return target

    monkeypatch.setattr(application_targets, "resident", resolve)
    page = ArchivePage()
    page.feed(_prepare_knowledge_html().decode())
    assert page.resident == ""
    target["resident_id"] = "resident_abcd12345678"
    page.feed(_prepare_knowledge_html().decode())
    assert page.resident == target["resident_id"]
