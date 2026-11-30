"""Registered Paper operations for the signed-in workspace."""
import re

from management_common.principal.principal_core import actor_principal
from management_portal.hatg.contracts import InstructionError
from management_portal.web import page_api_auth
from .page_access import authorize_write, payload_project_ids


def caller_auth(inv):
    actor = inv.caller
    principal = actor_principal(actor)
    if principal.kind == "user":
        return {"type": "user", "id": actor}
    if principal.kind != "resident":
        raise PermissionError("Paper requires a User or Resident")
    return {"type": "agent", "id": actor, "lineage_id": inv.argument("lineage_id", "")}


def required(data, key):
    value = str(data.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} required")
    return value


def check_write(data, actor, *, registration=False):
    from management_portal.web import web_accounts, web_resources
    authorize_write(data, actor, registration=registration, project_ids=payload_project_ids,
                    require_resource=web_resources._require_resource,
                    require_active_actor=web_accounts._require_active_actor)


def list_paper_library(data, actor):
    from . import library

    return library.list_library(data, actor=actor)


def get_paper_detail(data, actor):
    from management_portal.web import web_resources
    from . import detail

    web_resources._require_resource(required(data, "id"), actor)
    return detail.get_paper_detail(required(data, "id"), data.get("sections") or None)


def get_paper_registration_draft(data, actor):
    from . import registration

    return registration.get_paper_registration_draft(required(data, "upload_id"), actor)


def list_recent_paper_reading(data, actor):
    from . import recent

    return recent.list_recent(data, actor=actor)


def list_paper_research_chats(data, actor):
    from . import chat_research

    return chat_research.catalog(data, actor=actor)


def get_paper_review_status(data, actor):
    from management_portal.web import web_resources
    from . import reviews

    job = data.get("job_id", "")
    paper = data.get("paper_id") or (reviews.review_job_paper_id(job) if job else "")
    if paper or job:
        web_resources._require_resource(paper, actor)
    return reviews.get_review_status(actor=actor, job_id=job, paper_id=paper)


def list_paper_semantic_searches(data, actor):
    from management_portal.resources import semantic_search_jobs

    return semantic_search_jobs.list_searches("paper", actor)


def list_paper_collection_jobs(data, actor):
    from . import collection_jobs

    return collection_jobs.list_paper_collection_jobs(actor)


def get_paper_api_docs(data, actor):
    from . import library

    return library.api_docs()


def get_paper_deep_read_status(data, actor):
    from . import reading_jobs

    return reading_jobs.get_deep_read_status(actor=actor, job_id=data.get("job_id", ""), paper_id=data.get("paper_id", ""))


def get_paper_experiment_status(data, actor):
    from . import reading_jobs

    return reading_jobs.get_exp_status(actor=actor, job_id=data.get("job_id", ""), paper_id=data.get("paper_id", ""))


def list_paper_ccf_venues(data, actor):
    from . import ccf

    return ccf.ccf_venues(data)


def list_paper_ccf_years(data, actor):
    from . import ccf

    return ccf.ccf_years(data)


def list_paper_ccf_papers(data, actor):
    from . import ccf

    return ccf.ccf_papers(data)


def create_paper_research_chat(data, actor):
    from . import chat_research

    check_write(data, actor)
    return chat_research.create_chat(data, actor)


def select_paper_research_chat(data, actor):
    from . import chat_research

    check_write(data, actor)
    return chat_research.select_chat(data, actor)


def retry_paper_research_chat(data, actor):
    from . import chat_research

    check_write(data, actor)
    return chat_research.retry_chat(data, actor)


def enrich_paper_ccf_entry(data, actor):
    from . import ccf_enrichment

    check_write(data, actor)
    return ccf_enrichment.ccf_paper_enrichment(data, actor)


def start_paper_review(data, actor):
    from . import reviews

    check_write(data, actor)
    return reviews.start_review(data, actor)


def start_paper_experiment(data, actor):
    from . import reading_jobs

    check_write(data, actor)
    return reading_jobs.start_exp(data, actor)


def create_paper_note(data, actor):
    from . import notes

    check_write(data, actor)
    return notes.create_note(data, actor)


def delete_paper_note(data, actor):
    from . import notes

    check_write(data, actor)
    return notes.delete_note(data, actor)


def extract_paper_references(data, actor):
    from . import refs

    check_write(data, actor)
    return refs.extract_refs(data, actor)


def register_paper_reference(data, actor):
    from . import refs

    check_write(data, actor)
    return refs.register_ref(data, actor)


def extract_paper_figures(data, actor):
    from . import figures

    check_write(data, actor)
    return figures.extract_figures(data, actor)


def explain_paper_figure(data, actor):
    from . import figure_jobs

    check_write(data, actor)
    return figure_jobs.start_figure_explanation(data, actor)


def generate_paper_figure(data, actor):
    from . import figure_jobs

    check_write(data, actor)
    return figure_jobs.start_figure_draft(data, actor)


def delete_generated_paper_figure(data, actor):
    from . import figure_jobs

    check_write(data, actor)
    return figure_jobs.delete_generated_figure(data, actor)


def start_paper_collection(data, actor):
    from . import collection_jobs

    check_write(data, actor)
    return collection_jobs.start_paper_collection(data, actor)


def delete_paper_collection_job(data, actor):
    from . import collection_jobs

    check_write(data, actor)
    return collection_jobs.delete_paper_collection_job(data, actor)


def start_paper_deep_read(data, actor):
    from . import reading_jobs

    check_write(data, actor)
    return reading_jobs.start_deep_read(data, actor)


def sync_paper_library(data, actor):
    from . import library

    return library.sync_catalog(data, actor)


def record_paper_reader_open(data, actor):
    from . import recent

    try:
        value = recent.record_open(data, actor=actor)
    except recent.PrincipalChanged as exc:
        raise InstructionError("instruction.conflict", "session_changed") from exc
    return value


def register_paper_from_page(data, actor):
    from management_portal.web import web_resources
    from . import registration

    operation_id = data.pop("registration_key", "")
    if operation_id and not re.fullmatch(r"[!-~]{1,200}", operation_id):
        raise ValueError("invalid registration key")
    check_write(data, actor, registration=True)
    value = registration.register_paper(data, actor, operation_id=operation_id)
    web_resources._notify_resource_index(resource_id=str((value.get("paper") or {}).get("id") or value.get("id") or ""),
                                         resource_type="paper", kind="created")
    return value


def register_paper_ccf_entry(data, actor):
    from management_portal.web import web_resources
    from . import ccf

    check_write(data, actor, registration=True)
    value = ccf.register_ccf_dblp_paper(data, actor)
    web_resources._notify_resource_index(resource_id=str(value.get("id") or ""),
                                         resource_type="paper", kind="created")
    return value


def start_paper_semantic_search(data, actor):
    from management_portal.web import web_resources
    from management_portal.resources import semantic_search_jobs

    check_write(data, actor)
    value = semantic_search_jobs.start_search("paper", data, actor)
    web_resources._notify_resource_index(resource_id=str(value.get("search_id") or ""),
                                         resource_type="search", kind="created")
    return value


def refresh_paper_semantic_search(data, actor):
    from management_portal.web import web_resources
    from management_portal.resources import semantic_search_jobs

    check_write(data, actor)
    value = semantic_search_jobs.refresh_search("paper", data, actor)
    web_resources._notify_resource_index(resource_id=str(value.get("search_id") or ""),
                                         resource_type="search", kind="updated")
    return value


def delete_paper_semantic_search(data, actor):
    from management_portal.web import web_resources
    from management_portal.resources import semantic_search_jobs

    check_write(data, actor)
    value = semantic_search_jobs.delete_search("paper", data, actor)
    web_resources._notify_resource_index(resource_id=str(value.get("search_id") or ""),
                                         resource_type="search", kind="deleted")
    return value


def get_paper_chat_workspace(data, actor):
    from management_portal.web.views import resident_workspace_adapter

    if data.get("surface") != "paper":
        raise ValueError("Paper workspace required")
    context = {key: data[key] for key in ("project_id", "paper_id", "query") if data.get(key)}
    return resident_workspace_adapter.get_workspace(actor, "paper", data.get("workspace_key", ""), context)


def prepare_paper_chat_workspace(data, actor):
    from management_portal.web.views import resident_workspace_adapter

    if data.get("surface") != "paper":
        raise ValueError("Paper workspace required")
    try:
        return resident_workspace_adapter.prepare_workspace(actor, data)
    except KeyError as exc:
        raise ValueError(str(exc)) from exc


def page_operation(operation):
    def execute(inv):
        actor = page_api_auth.authorize(caller_auth(inv))
        return {"value": operation(inv.argument("input"), actor)}
    return execute


HANDLERS = {
    "ListPaperLibrary": page_operation(list_paper_library),
    "GetPaperDetail": page_operation(get_paper_detail),
    "GetPaperRegistrationDraft": page_operation(get_paper_registration_draft),
    "ListRecentPaperReading": page_operation(list_recent_paper_reading),
    "ListPaperResearchChats": page_operation(list_paper_research_chats),
    "GetPaperReviewStatus": page_operation(get_paper_review_status),
    "ListPaperSemanticSearches": page_operation(list_paper_semantic_searches),
    "ListPaperCollectionJobs": page_operation(list_paper_collection_jobs),
    "GetPaperApiDocs": page_operation(get_paper_api_docs),
    "GetPaperDeepReadStatus": page_operation(get_paper_deep_read_status),
    "GetPaperExperimentStatus": page_operation(get_paper_experiment_status),
    "ListPaperCCFVenues": page_operation(list_paper_ccf_venues),
    "ListPaperCCFYears": page_operation(list_paper_ccf_years),
    "ListPaperCCFPapers": page_operation(list_paper_ccf_papers),
    "CreatePaperResearchChat": page_operation(create_paper_research_chat),
    "SelectPaperResearchChat": page_operation(select_paper_research_chat),
    "RetryPaperResearchChat": page_operation(retry_paper_research_chat),
    "EnrichPaperCCFEntry": page_operation(enrich_paper_ccf_entry),
    "StartPaperReview": page_operation(start_paper_review),
    "StartPaperExperiment": page_operation(start_paper_experiment),
    "CreatePaperNote": page_operation(create_paper_note),
    "DeletePaperNote": page_operation(delete_paper_note),
    "ExtractPaperReferences": page_operation(extract_paper_references),
    "RegisterPaperReference": page_operation(register_paper_reference),
    "ExtractPaperFigures": page_operation(extract_paper_figures),
    "ExplainPaperFigure": page_operation(explain_paper_figure),
    "GeneratePaperFigure": page_operation(generate_paper_figure),
    "DeleteGeneratedPaperFigure": page_operation(delete_generated_paper_figure),
    "StartPaperCollection": page_operation(start_paper_collection),
    "DeletePaperCollectionJob": page_operation(delete_paper_collection_job),
    "StartPaperDeepRead": page_operation(start_paper_deep_read),
    "SyncPaperLibrary": page_operation(sync_paper_library),
    "RecordPaperReaderOpen": page_operation(record_paper_reader_open),
    "RegisterPaperFromPage": page_operation(register_paper_from_page),
    "RegisterPaperCCFEntry": page_operation(register_paper_ccf_entry),
    "StartPaperSemanticSearch": page_operation(start_paper_semantic_search),
    "RefreshPaperSemanticSearch": page_operation(refresh_paper_semantic_search),
    "DeletePaperSemanticSearch": page_operation(delete_paper_semantic_search),
    "GetPaperChatWorkspace": page_operation(get_paper_chat_workspace),
    "PreparePaperChatWorkspace": page_operation(prepare_paper_chat_workspace),
}
