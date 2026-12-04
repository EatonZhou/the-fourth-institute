"""Discover active Paper work once per elected Web lifespan."""
from functools import partial
import hashlib
import heapq
import itertools
import logging
import threading
import time

from . import state_store as store

LOGGER = logging.getLogger(__name__)


def _table_work(kind, launch, job_id=None):
    column = {"deep_read_jobs": "resident_handoff", "exp_jobs": "usage", "review_jobs": "process_owner"}[kind]
    predicate = " AND job_id=%s" if job_id else ""
    with store.database().read() as connection:
        rows = connection.execute(
            f"SELECT job_id,{column} FROM {kind} WHERE status IN ('queued','running')" + predicate,
            (job_id,) if job_id else ()).fetchall()
    for row in rows:
        envelope = row[column] or {}
        if kind != "deep_read_jobs":
            envelope = envelope.get("_job_execution") or {}
        yield envelope, partial(launch, dict(row)), partial(_table_work, kind, launch, row["job_id"])


def _figure_work(paper_id, identity=None):
    from ...resources.registry_store import get_registry_store
    from .figure_recovery import active_entries, registered_figures
    from .figure_jobs import _resume_figure_task
    paper, figures = registered_figures(paper_id, get_registry_store().get("paper", paper_id))
    for figure, item in active_entries(figures):
        key = figure["figure_id"], item["generated_id"] if item else None
        if identity is None or identity == key:
            envelope = (item or figure).get("_job_execution") or {}
            yield envelope, partial(_resume_figure_task, paper, figure, item), partial(_figure_work, paper_id, key)


def recovery_loop(stop):
    from .reading_jobs import _launch_deep_read_business_task, _start_exp_task
    from .reviews import _start_review_task
    database = store.database()
    pg = database.database
    key = int.from_bytes(hashlib.sha256((pg.schema + ":paper-recovery").encode()).digest()[:8], "big", signed=True)
    with pg.advisory_lock(key, blocking=False) as elected:
        if not elected:
            return
        with database.read() as connection:
            db_now = float(connection.execute("SELECT extract(epoch FROM clock_timestamp())").fetchone()[0])
            origin = time.monotonic()
            paper_ids = [row[0] for row in connection.execute("SELECT paper_id FROM active_figure_papers")]
        pending = []
        order = itertools.count()

        def discover(fetch):
            try:
                for envelope, launch, refresh in fetch():
                    if stop.is_set():
                        return
                    expires = float((envelope.get("_execution_lease") or {}).get("expires_at") or 0)
                    deadline = origin + (expires - db_now)
                    if deadline > time.monotonic():
                        heapq.heappush(pending, (deadline, next(order), refresh))
                    else:
                        try:
                            launch()
                        except Exception:
                            LOGGER.exception("Could not launch recovered Paper task %s", refresh)
                            heapq.heappush(pending, (time.monotonic() + 60, next(order), refresh))
            except Exception:
                LOGGER.exception("Paper recovery failed for %s", fetch)
                heapq.heappush(pending, (time.monotonic() + 60, next(order), fetch))

        for kind, launch in (("deep_read_jobs", _launch_deep_read_business_task),
                             ("exp_jobs", _start_exp_task), ("review_jobs", _start_review_task)):
            discover(partial(_table_work, kind, launch))
        for paper_id in paper_ids:
            discover(partial(_figure_work, paper_id))
        while pending and not stop.is_set():
            deadline, _, refresh = heapq.heappop(pending)
            if not stop.wait(max(0, deadline - time.monotonic())) and not stop.is_set():
                discover(refresh)
        if not stop.is_set():
            stop.wait(None)


def _recover_at_startup(stop):
    while not stop.is_set():
        try:
            recovery_loop(stop)
            return
        except Exception:
            LOGGER.exception("Could not start Paper recovery")
            stop.wait(15)


def web_lifespan():
    stop = threading.Event()
    thread = threading.Thread(target=_recover_at_startup, args=(stop,), name="paper-job-recovery", daemon=True)
    thread.start()

    def close():
        stop.set()
        thread.join(timeout=2)

    return close
