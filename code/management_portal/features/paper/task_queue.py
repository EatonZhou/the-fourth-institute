"""Admission and cold-worker registration for Paper business tasks."""
from datetime import datetime, timezone
from functools import cache, partial

from management_common.tasks import store
from management_common.tasks.kinds import declaration
from ...resources import business_tasks
from management_common.resource.lifecycle import LifecycleStore, current_lifecycle, lifecycle_scope
from . import state_store

ACTIVE = {"queued", "running"}
TASK_LIFETIME = declaration("paper-summary").lifetime
# The scanner caps a returned delay at the stored deadline. Passive legacy
# jobs can go straight to expiry without polling for an unavailable actor.
WAIT_FOR_EXPIRY = TASK_LIFETIME.total_seconds()


def enqueue(kind, task_id, payload, *, connection=None, created_at=None, subject="", actor=""):
    deadline = (datetime.fromtimestamp(created_at, timezone.utc) + declaration("paper-" + kind).lifetime
                if created_at is not None else None)
    scope_id = current_lifecycle()
    if scope_id:
        payload = {**payload, "lifecycle_id": scope_id}
    options = dict(kind="paper-" + kind, task_id=task_id, payload=payload,
                   deadline_at=deadline, subject=subject or payload.get("paper_id", ""),
                   actor=actor or payload.get("actor", ""))
    def accept(conn):
        if kind == "summary":
            # A retried registration can arrive after the worker checkpointed its
            # original input. Compare admission facts independently of that checkpoint.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         ("paper-summary-admission:" + task_id,))
            old = store.read_task(conn, options["kind"], task_id)
            if old is not None:
                original = {k: v for k, v in old["payload"].items()
                            if k != "run_data" and (k != "job_id" or k in payload)}
                if original != payload or old["subject"] != options["subject"] or old["actor"] != options["actor"]:
                    raise ValueError("Paper summary ID reused with different input")
                return False
        return store.enqueue(conn, **options)
    if connection is not None:
        return accept(connection)
    with state_store.database().transaction() as conn:
        return accept(conn)


@cache
def _scoped(run):
    def invoke(task_id, payload):
        scope_id = payload.get("lifecycle_id")
        if not scope_id:
            return run(task_id, payload)
        scope = LifecycleStore().scope(scope_id)
        with lifecycle_scope(scope_id, actor=scope["actor"]):
            return run(task_id, payload)
    return invoke


@cache
def _table_handlers(table, target):
    from . import job_ownership
    adapter = job_ownership.TableAdapter(table)
    return (_scoped(partial(job_ownership.run_task, adapter=adapter, target=target)),
            partial(job_ownership.expire_task, adapter=adapter))


def register_handlers():
    from . import assets, registration, summaries, reading_jobs, reviews, figure_jobs, collection_jobs, ccf_enrichment, translation_service
    business_tasks.register("paper-collection", _scoped(collection_jobs.run_task),
                            collection_jobs.expire_task, on_cancel=_scoped(collection_jobs.cancel_task))
    business_tasks.register("paper-translation", _scoped(translation_service.run_task),
                            translation_service.expire_task, on_cancel=_scoped(translation_service.cancel_task))
    for kind, run, expire in (
        ("ccf", ccf_enrichment.run_task, ccf_enrichment.expire_task),
        ("summary", summaries.run_task, summaries.expire_task),
        ("assets", assets.run_task, assets.expire_task),
        ("registration-draft", registration.run_draft, registration.expire_draft),
        ("figure", figure_jobs.run_task, figure_jobs.expire_task),
    ):
        business_tasks.register("paper-" + kind, _scoped(run), expire)
    for kind, table, target in (
        ("deep-read", "deep_read_jobs", reading_jobs._run_deep_read_job),
        ("exp", "exp_jobs", reading_jobs._run_exp_job),
        ("review", "review_jobs", reviews._run_review_job),
    ):
        business_tasks.register("paper-" + kind, *_table_handlers(table, target))
