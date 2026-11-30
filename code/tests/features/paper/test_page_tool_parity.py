"""Compare Paper's browser Tool and existing HTTP adapters at the domain boundary.

:module: workflow.paper
"""
import pytest
from importlib import import_module
from unittest.mock import create_autospec

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tests.support.security_http_support import session_headers, session_resolver
from tests.features.paper.test_page_tools import call, client


CASES = (
    ('GET', '/paper/api/library', 'ListPaperLibrary', 'management_portal.features.paper.library.list_library'),
    ('GET', '/paper/api/papers/detail', 'GetPaperDetail', 'management_portal.features.paper.detail.get_paper_detail'),
    ('GET', '/paper/api/papers/registration-draft', 'GetPaperRegistrationDraft', 'management_portal.features.paper.registration.get_paper_registration_draft'),
    ('GET', '/paper/api/recent-reading', 'ListRecentPaperReading', 'management_portal.features.paper.recent.list_recent'),
    ('GET', '/paper/api/research/chats', 'ListPaperResearchChats', 'management_portal.features.paper.chat_research.catalog'),
    ('GET', '/paper/api/reviews/status', 'GetPaperReviewStatus', 'management_portal.features.paper.reviews.get_review_status'),
    ('GET', '/paper/api/semantic-searches', 'ListPaperSemanticSearches', 'management_portal.resources.semantic_search_jobs.list_searches'),
    ('GET', '/paper/api/collector/jobs', 'ListPaperCollectionJobs', 'management_portal.features.paper.collection_jobs.list_paper_collection_jobs'),
    ('GET', '/paper/api/docs', 'GetPaperApiDocs', 'management_portal.features.paper.library.api_docs'),
    ('GET', '/paper/api/deep-read/status', 'GetPaperDeepReadStatus', 'management_portal.features.paper.reading_jobs.get_deep_read_status'),
    ('GET', '/paper/api/exp/status', 'GetPaperExperimentStatus', 'management_portal.features.paper.reading_jobs.get_exp_status'),
    ('GET', '/paper/api/ccf/venues', 'ListPaperCCFVenues', 'management_portal.features.paper.ccf.ccf_venues'),
    ('GET', '/paper/api/ccf/years', 'ListPaperCCFYears', 'management_portal.features.paper.ccf.ccf_years'),
    ('GET', '/paper/api/ccf/papers', 'ListPaperCCFPapers', 'management_portal.features.paper.ccf.ccf_papers'),
    ('POST', '/paper/api/research/chats/create', 'CreatePaperResearchChat', 'management_portal.features.paper.chat_research.create_chat'),
    ('POST', '/paper/api/research/chats/select', 'SelectPaperResearchChat', 'management_portal.features.paper.chat_research.select_chat'),
    ('POST', '/paper/api/research/chats/retry', 'RetryPaperResearchChat', 'management_portal.features.paper.chat_research.retry_chat'),
    ('POST', '/paper/api/ccf/enrich', 'EnrichPaperCCFEntry', 'management_portal.features.paper.ccf_enrichment.ccf_paper_enrichment'),
    ('POST', '/paper/api/reviews/start', 'StartPaperReview', 'management_portal.features.paper.reviews.start_review'),
    ('POST', '/paper/api/exp/start', 'StartPaperExperiment', 'management_portal.features.paper.reading_jobs.start_exp'),
    ('POST', '/paper/api/notes/create', 'CreatePaperNote', 'management_portal.features.paper.notes.create_note'),
    ('POST', '/paper/api/notes/delete', 'DeletePaperNote', 'management_portal.features.paper.notes.delete_note'),
    ('POST', '/paper/api/refs/extract', 'ExtractPaperReferences', 'management_portal.features.paper.refs.extract_refs'),
    ('POST', '/paper/api/refs/register', 'RegisterPaperReference', 'management_portal.features.paper.refs.register_ref'),
    ('POST', '/paper/api/figures/extract', 'ExtractPaperFigures', 'management_portal.features.paper.figures.extract_figures'),
    ('POST', '/paper/api/figures/explain', 'ExplainPaperFigure', 'management_portal.features.paper.figure_jobs.start_figure_explanation'),
    ('POST', '/paper/api/figures/generate', 'GeneratePaperFigure', 'management_portal.features.paper.figure_jobs.start_figure_draft'),
    ('POST', '/paper/api/figures/generated/delete', 'DeleteGeneratedPaperFigure', 'management_portal.features.paper.figure_jobs.delete_generated_figure'),
    ('POST', '/paper/api/collector/start', 'StartPaperCollection', 'management_portal.features.paper.collection_jobs.start_paper_collection'),
    ('POST', '/paper/api/collector/delete', 'DeletePaperCollectionJob', 'management_portal.features.paper.collection_jobs.delete_paper_collection_job'),
    ('POST', '/paper/api/deep-read/start', 'StartPaperDeepRead', 'management_portal.features.paper.reading_jobs.start_deep_read'),
    ('POST', '/paper/api/library/sync', 'SyncPaperLibrary', 'management_portal.features.paper.library.sync_catalog'),
    ('POST', '/paper/api/recent-reading/open', 'RecordPaperReaderOpen', 'management_portal.features.paper.recent.record_open'),
    ('POST', '/paper/api/papers/register', 'RegisterPaperFromPage', 'management_portal.features.paper.registration.register_paper'),
    ('POST', '/paper/api/ccf/register', 'RegisterPaperCCFEntry', 'management_portal.features.paper.ccf.register_ccf_dblp_paper'),
    ('POST', '/paper/api/semantic-search/start', 'StartPaperSemanticSearch', 'management_portal.resources.semantic_search_jobs.start_search'),
    ('POST', '/paper/api/semantic-search/refresh', 'RefreshPaperSemanticSearch', 'management_portal.resources.semantic_search_jobs.refresh_search'),
    ('POST', '/paper/api/semantic-search/delete', 'DeletePaperSemanticSearch', 'management_portal.resources.semantic_search_jobs.delete_search'),
    ('GET', '/chat-workspace/api/session', 'GetPaperChatWorkspace', 'management_portal.web.views.resident_workspace_adapter.get_workspace'),
    ('POST', '/chat-workspace/api/prepare', 'PreparePaperChatWorkspace', 'management_portal.web.views.resident_workspace_adapter.prepare_workspace'),
)

@pytest.mark.parametrize("method,path,op,target", CASES, ids=[row[2] for row in CASES])
def test_page_adapters_pass_the_same_actor_inputs_and_index_events(client, monkeypatch, method, path, op, target):
    from management_portal.web import asgi, web_resources
    app = Starlette(routes=[Route("/{path:path}", asgi.portal_http, methods=["GET", "POST"])])
    app.state.resolve_browser_session = session_resolver("alice")
    events = []
    monkeypatch.setattr(web_resources, "_require_resource", lambda *args: events.append(("require", args)))
    monkeypatch.setattr(web_resources, "_notify_resource_index", lambda **kwargs: events.append(("index", kwargs)))

    with TestClient(app) as http:
        module, fn = target.rsplit(".", 1)
        owner = import_module(module)
        result = {"id": "paper_000000000001", "search_id": "search_fixture",
                  "paper": {"id": "paper_000000000001"}}
        boundary = create_autospec(getattr(owner, fn), return_value=result)
        data = {"id": result["id"], "paper_id": result["id"], "upload_id": "upload_fixture",
                "sections": "base", "limit": "2", "job_id": "job_fixture"}
        if "Workspace" in op:
            data = {"surface": "paper", "workspace_key": "single", "paper_id": result["id"]}
        with monkeypatch.context() as patch:
            patch.setattr(owner, fn, boundary)
            if path.startswith("/paper/api/semantic-search/"):
                # The three HTTP write routes bind their domain function at route assembly.
                from management_portal.features.paper import http as paper_http
                from management_portal.web import serve_management_portal
                from management_portal.web.http_routes import RouteDispatcher
                patch.setattr(serve_management_portal, "_PORTAL_HTTP_ROUTES", RouteDispatcher(paper_http.routes(None)))
            headers = session_headers()
            if op == "RegisterPaperFromPage":
                headers["Idempotency-Key"] = "registration-retry"
            events.clear()
            legacy = http.request(method, path, headers=headers, **({"params": data} if method == "GET" else {"json": data}))
            assert legacy.status_code == 200 and legacy.json() == result, (op, legacy.text)
            assert boundary.call_count == 1, op
            received, before = boundary.call_args, list(events)
            boundary.reset_mock()
            events.clear()
            if op == "RegisterPaperFromPage":
                data["registration_key"] = headers["Idempotency-Key"]
            response = call(client, op, {"input": data})
            assert response.status_code == 200, (op, response.text)
            assert response.json()["result"]["value"] == result, op
            assert boundary.call_count == 1 and boundary.call_args == received, (op, received, boundary.call_args)
            assert events == before, (op, before, events)
            print(op, "HTTP/Tool match")
