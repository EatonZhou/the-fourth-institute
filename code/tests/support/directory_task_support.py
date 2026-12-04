"""Advance due directory work deterministically in an isolated test namespace."""
from management_common.directory.cleanup_store import current_kind


def run_directory_tasks(store, *, cleanup_id=None, limit=100):
    with store.database.read() as connection:
        candidates = connection.execute(f"""SELECT cleanup_id FROM {store.rows}
            WHERE kind=%s AND state IN ('queued','running') AND available_at<=now()
            AND (%s::text IS NULL OR cleanup_id=%s) ORDER BY available_at,cleanup_id""",
            (current_kind(), cleanup_id, cleanup_id)).fetchall()
    outcomes = []
    for candidate in candidates:
        outcome = store.advance(candidate['cleanup_id'])
        if (outcome['state'] != 'running' and
                outcome['last_error'] != 'Waiting for overlapping directory reservation'):
            outcomes.append(outcome)
        if len(outcomes) >= limit:
            break
    return outcomes
