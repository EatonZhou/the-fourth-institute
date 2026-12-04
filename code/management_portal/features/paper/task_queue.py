"""Admission and cold-worker registration for Paper business tasks."""
from datetime import datetime, timedelta, timezone
from functools import cache, partial

from ...resources import business_tasks
from management_common.resource.lifecycle import LifecycleStore, current_lifecycle, lifecycle_scope
from . import state_store

ACTIVE = {"queued", "running"}
TASK_LIFETIME = timedelta(hours=18)
# The scanner caps a returned delay at the stored deadline. Passive legacy
# jobs can go straight to expiry without polling for an unavailable actor.
WAIT_FOR_EXPIRY = TASK_LIFETIME.total_seconds()


def enqueue(kind, task_id, payload, *, connection=None, created_at=None):
    issued = datetime.now(timezone.utc) if created_at is None else datetime.fromtimestamp(created_at, timezone.utc)
    scope_id = current_lifecycle()
    if scope_id:
        payload = {**payload, "lifecycle_id": scope_id}
    options = dict(kind="paper-" + kind, task_id=task_id, payload=payload,
                   deadline_at=issued + TASK_LIFETIME)
    if connection is not None:
        return business_tasks.enqueue(connection, **options)
    with state_store.database().transaction() as conn:
        return business_tasks.enqueue(conn, **options)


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
    for kind, run, expire in (
        ("translation", translation_service.run_task, translation_service.expire_task),
        ("collection", collection_jobs.run_task, collection_jobs.expire_task),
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
