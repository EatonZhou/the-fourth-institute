"""Registered Paper operations for the signed-in workspace."""
import re
from contextlib import nullcontext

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


HANDLERS = {}


def page_operation(name, *, write=False, collector=False):
    """Register the ISA name next to its adapter. Keep feature imports lazy."""
    def register(operation):
        def execute(inv):
            auth = caller_auth(inv)
            actor = page_api_auth.authorize(auth)
            data = inv.argument("input")
            context = nullcontext()
            if collector:
                from .collector import authenticated_request
                context = authenticated_request(auth)
            with context:
                if write:
                    check_write(data, actor)
                return {"value": operation(data, actor)}

        HANDLERS[name] = execute
        return operation
    return register


@page_operation("ListPaperLibrary")
def list_paper_library(data, actor):
    from . import library
    return library.list_library(data, actor=actor)


@page_operation("GetPaperDetail")
def get_paper_detail(data, actor):
    from management_portal.web import web_resources
    from . import detail

    identifier = required(data, "id")
    web_resources._require_resource(identifier, actor)
    return detail.get_paper_detail(identifier, data.get("sections") or None)


@page_operation("GetPaperRegistrationDraft")
def get_paper_registration_draft(data, actor):
    from . import registration
    return registration.get_paper_registration_draft(required(data, "upload_id"), actor)


@page_operation("ListRecentPaperReading")
def list_recent_paper_reading(data, actor):
    from . import recent
    return recent.list_recent(data, actor=actor)


@page_operation("ListPaperResearchChats")
def list_paper_research_chats(data, actor):
    from . import chat_research
    return chat_research.catalog(data, actor=actor)


@page_operation("GetPaperReviewStatus")
def get_paper_review_status(data, actor):
    from management_portal.web import web_resources
    from . import reviews

    job = data.get("job_id", "")
    paper = data.get("paper_id") or (reviews.review_job_paper_id(job) if job else "")
    if paper or job:
        web_resources._require_resource(paper, actor)
    return reviews.get_review_status(actor=actor, job_id=job, paper_id=paper)


@page_operation("ListPaperCollectionJobs", collector=True)
def list_paper_collection_jobs(data, actor):
    from . import collection_jobs
    return collection_jobs.list_paper_collection_jobs(actor)


@page_operation("GetPaperApiDocs")
def get_paper_api_docs(data, actor):
    from . import library
    return library.api_docs()


@page_operation("ListPaperDeepReadProvenanceCandidates")
def provenance_candidates(data, actor):
    from . import reading_jobs
    return reading_jobs.provenance_candidates(actor)


@page_operation("GetPaperDeepReadStatus")
def get_paper_deep_read_status(data, actor):
    from . import reading_jobs
    return reading_jobs.get_deep_read_status(actor=actor, job_id=data.get("job_id", ""), paper_id=data.get("paper_id", ""))


@page_operation("GetPaperExperimentStatus")
def get_paper_experiment_status(data, actor):
    from . import reading_jobs
    return reading_jobs.get_exp_status(actor=actor, job_id=data.get("job_id", ""), paper_id=data.get("paper_id", ""))


@page_operation("ListPaperCCFVenues")
def list_paper_ccf_venues(data, actor):
    from . import ccf
    return ccf.ccf_venues(data)


@page_operation("ListPaperCCFYears")
def list_paper_ccf_years(data, actor):
    from . import ccf
    return ccf.ccf_years(data)


@page_operation("ListPaperCCFPapers")
def list_paper_ccf_papers(data, actor):
    from . import ccf
    return ccf.ccf_papers(data)


@page_operation("CreatePaperResearchChat", write=True)
def create_paper_research_chat(data, actor):
    from . import chat_research
    return chat_research.create_chat(data, actor)


@page_operation("SelectPaperResearchChat", write=True)
def select_paper_research_chat(data, actor):
    from . import chat_research
    return chat_research.select_chat(data, actor)


@page_operation("RetryPaperResearchChat", write=True)
def retry_paper_research_chat(data, actor):
    from . import chat_research
    return chat_research.retry_chat(data, actor)


@page_operation("EnrichPaperCCFEntry", write=True)
def enrich_paper_ccf_entry(data, actor):
    from . import ccf_enrichment
    return ccf_enrichment.ccf_paper_enrichment(data, actor)


@page_operation("StartPaperReview", write=True)
def start_paper_review(data, actor):
    from . import reviews
    return reviews.start_review(data, actor)


@page_operation("StartPaperExperiment", write=True)
def start_paper_experiment(data, actor):
    from . import reading_jobs
    return reading_jobs.start_exp(data, actor)


@page_operation("CreatePaperNote", write=True)
def create_paper_note(data, actor):
    from . import notes
    return notes.create_note(data, actor)


@page_operation("DeletePaperNote", write=True)
def delete_paper_note(data, actor):
    from . import notes
    return notes.delete_note(data, actor)


@page_operation("ExtractPaperReferences", write=True)
def extract_paper_references(data, actor):
    from . import refs
    return refs.extract_refs(data, actor)


@page_operation("RegisterPaperReference", write=True)
def register_paper_reference(data, actor):
    from . import refs
    return refs.register_ref(data, actor)


@page_operation("ExtractPaperFigures", write=True)
def extract_paper_figures(data, actor):
    from . import figures
    return figures.extract_figures(data, actor)


@page_operation("ExplainPaperFigure", write=True)
def explain_paper_figure(data, actor):
    from . import figure_jobs
    return figure_jobs.start_figure_explanation(data, actor)


@page_operation("GeneratePaperFigure", write=True)
def generate_paper_figure(data, actor):
    from . import figure_jobs
    return figure_jobs.start_figure_draft(data, actor)


@page_operation("DeleteGeneratedPaperFigure", write=True)
def delete_generated_paper_figure(data, actor):
    from . import figure_jobs
    return figure_jobs.delete_generated_figure(data, actor)


@page_operation("StartPaperCollection", write=True, collector=True)
def start_paper_collection(data, actor):
    from . import collection_jobs
    return collection_jobs.start_paper_collection(data, actor)


@page_operation("DeletePaperCollectionJob", write=True, collector=True)
def delete_paper_collection_job(data, actor):
    from . import collection_jobs
    return collection_jobs.delete_paper_collection_job(data, actor)


@page_operation("RefreshPaperDeepReadProvenance", write=True)
def refresh_deep_read_provenance(data, actor):
    from . import reading_jobs
    return reading_jobs.refresh_deep_read_provenance(data, actor)


@page_operation("RecoverPaperDeepRead", write=True)
def recover_deep_read(data, actor):
    from . import reading_jobs
    return reading_jobs.recover_deep_read(data, actor)


@page_operation("StartPaperDeepRead", write=True)
def start_paper_deep_read(data, actor):
    from . import reading_jobs
    return reading_jobs.start_deep_read(data, actor)


@page_operation("SyncPaperLibrary")
def sync_paper_library(data, actor):
    from . import library
    return library.sync_catalog(data, actor)


@page_operation("RecordPaperReaderOpen")
def record_paper_reader_open(data, actor):
    from . import recent

    try:
        value = recent.record_open(data, actor=actor)
    except recent.PrincipalChanged as exc:
        raise InstructionError("instruction.conflict", "session_changed") from exc
    return value


@page_operation("RegisterPaperFromPage")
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


@page_operation("RegisterPaperCCFEntry")
def register_paper_ccf_entry(data, actor):
    from management_portal.web import web_resources
    from . import ccf

    check_write(data, actor, registration=True)
    value = ccf.register_ccf_dblp_paper(data, actor)
    web_resources._notify_resource_index(resource_id=str(value.get("id") or ""),
                                         resource_type="paper", kind="created")
    return value


@page_operation("GetPaperChatWorkspace")
def get_paper_chat_workspace(data, actor):
    from management_portal.web.views import resident_workspace_adapter

    if data.get("surface") != "paper":
        raise ValueError("Paper workspace required")
    context = {key: data[key] for key in ("project_id", "paper_id", "query") if data.get(key)}
    return resident_workspace_adapter.get_workspace(actor, "paper", data.get("workspace_key", ""), context)


@page_operation("PreparePaperChatWorkspace")
def prepare_paper_chat_workspace(data, actor):
    from management_portal.web.views import resident_workspace_adapter

    if data.get("surface") != "paper":
        raise ValueError("Paper workspace required")
    try:
        return resident_workspace_adapter.prepare_workspace(actor, data)
    except KeyError as exc:
        raise ValueError(str(exc)) from exc
