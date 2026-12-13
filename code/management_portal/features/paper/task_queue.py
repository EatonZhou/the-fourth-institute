"""Public queue entry points and cold-worker registration for Paper tasks."""
from functools import cache, partial

from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
from management_common.tasks import runtime as task_runtime

from .task_admission import enqueue as enqueue

ACTIVE = {"queued", "running"}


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
    task_runtime.register("paper-collection", _scoped(collection_jobs.run_task),
                            collection_jobs.expire_task, on_cancel=_scoped(collection_jobs.cancel_task))
    task_runtime.register("paper-translation", _scoped(translation_service.run_task),
                            translation_service.expire_task, on_cancel=_scoped(translation_service.cancel_task))
    for kind, run, expire in (
        ("ccf", ccf_enrichment.run_task, ccf_enrichment.expire_task),
        ("summary", summaries.run_task, summaries.expire_task),
        ("assets", assets.run_task, assets.expire_task),
        ("registration-draft", registration.run_draft, registration.expire_draft),
        ("figure", figure_jobs.run_task, figure_jobs.expire_task),
    ):
        task_runtime.register("paper-" + kind, _scoped(run), expire)
    for kind, table, target in (
        ("deep-read", "deep_read_jobs", reading_jobs._run_deep_read_job),
        ("exp", "exp_jobs", reading_jobs._run_exp_job),
        ("review", "review_jobs", reviews._run_review_job),
    ):
        task_runtime.register("paper-" + kind, *_table_handlers(table, target))
