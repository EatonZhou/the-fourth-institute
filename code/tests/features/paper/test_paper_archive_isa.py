from types import SimpleNamespace
from unittest.mock import Mock

from management_portal.features.paper import registration, web_isa
from management_portal.web import web_resources


def test_register_as_caller(monkeypatch):
    register = Mock(return_value={"paper": {"id": "paper_0123456789ab"}})
    monkeypatch.setattr(registration, "register_paper", register)
    check = Mock()
    monkeypatch.setattr(web_resources, "_require_resource", check)
    monkeypatch.setattr(web_resources, "_notify_resource_index", Mock())
    inv = SimpleNamespace(arguments={"title": "Paper", "project_ids": ["project_sample"]},
                          caller="resident_123456789abc", idempotency_key="stable")
    assert web_isa.register_paper(inv) == {"paper_id": "paper_0123456789ab"}
    check.assert_called_once_with("project_sample", inv.caller)
    register.assert_called_once_with({"title": "Paper", "project_ids": ["project_sample"],
                                      "session": "project_sample"}, inv.caller, operation_id="RegisterPaper:stable")
