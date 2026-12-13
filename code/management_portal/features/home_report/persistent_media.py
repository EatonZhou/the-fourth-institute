"""Web task entry points for persistent report and explanation media."""
from management_common.tasks import runtime as task_runtime

from .media_bundles import (
    KIND, PersistentMedia, discover_candidate as discover_candidate,
    import_candidate as import_candidate, install_import as install_import,
)
from .store import ReportStore


def run_media(task_id, payload):
    return PersistentMedia(ReportStore()).run(task_id, payload)


def expire_media(task_id, payload, reason):
    PersistentMedia(ReportStore()).finish(task_id, payload, 'failed', error=reason)


def register_tasks():
    from . import home_explanation_media
    task_runtime.register(KIND, run_media, expire_media)
    home_explanation_media.register_tasks()
