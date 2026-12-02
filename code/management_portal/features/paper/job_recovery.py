"""Resume active Paper jobs during the Web server lifespan."""
import threading

from . import state_store as store


def recovery_loop(stop):
    """Server lifecycle recovery; readers never launch or repair jobs."""
    from .reading_jobs import _launch_deep_read_business_task
    while not stop.is_set():
        try:
            with store.database().read() as connection:
                jobs = [store.decode("deep_read_jobs", row) for row in connection.execute(
                    "SELECT * FROM deep_read_jobs WHERE status IN ('queued','running') ORDER BY created_at,job_id"
                ).fetchall()]
            for job in jobs:
                _launch_deep_read_business_task(job)
            from .reading_jobs import _start_exp_task
            from .reviews import _start_review_task
            for kind, launch in (("exp_jobs", _start_exp_task), ("review_jobs", _start_review_task)):
                with store.database().read() as connection:
                    rows = connection.execute(
                        f"SELECT * FROM {kind} WHERE status IN ('queued','running') ORDER BY created_at,job_id"
                    ).fetchall()
                    pending = store.decode_many(connection, kind, rows)
                for job in pending:
                    launch(job)
            from .store import _all_papers
            from .figure_jobs import _resume_figure_tasks
            for paper in _all_papers():
                _resume_figure_tasks(paper)
        except Exception as exc:
            print(f"[paper-job-recovery] {type(exc).__name__}: {exc}", flush=True)
        stop.wait(15)


def web_lifespan():
    stop = threading.Event()
    thread = threading.Thread(target=recovery_loop, args=(stop,), name="paper-job-recovery", daemon=True)
    thread.start()
    def close():
        stop.set()
        thread.join(timeout=2)
    return close
