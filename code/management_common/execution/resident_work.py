"""Society-owned work identity used by Resident and Execution on the caller's transaction."""

from collections.abc import Mapping

from management_common.location_records import located_record
from management_common.terminal_status import TERMINAL_STATUSES


def outcome(job: Mapping[str, object]) -> str:
    return str(job.get("outcome") or "").strip().lower()


def is_active(job: Mapping[str, object]) -> bool:
    return bool(str(job.get("execution_id") or "").strip()) and not (
        outcome(job) in TERMINAL_STATUSES
        or str(job.get("finished_at") or "").strip()
    )


def has_completion_continuation(job: Mapping[str, object]) -> bool:
    return bool(
        is_active(job)
        and str(job.get("continuation_id") or "").strip()
    )


def matches_continuation(
    job: Mapping[str, object],
    continuation_id: str,
) -> bool:
    return (
        str(job.get("continuation_id") or "")
        == str(continuation_id or "")
        and has_completion_continuation(job)
    )


def promotion_candidate(connection, resident_id: str, initialization_id: str, continuation_id: str):
    """Hold only this work row until the binding, trace and receipt commit together.

    A new continuation may reuse an attempt. A queue edit, on the other hand,
    does not invalidate it, so a row revision is not an ownership token.
    """
    from management_common.portal.database import _database_schema

    row = connection.execute(
        f"""SELECT execution_id, progress_json, preparation_json->'initialization_recovery' AS attempt
            FROM "{_database_schema('society')}".resident_execution_work
            WHERE resident_id=%s FOR SHARE""", (resident_id,),
    ).fetchone()
    if not row or not row['attempt']:
        return None
    job = dict(located_record(row['progress_json']), execution_id=row['execution_id'])
    attempt = located_record(row['attempt'])
    if (job.get('operation') == 'context_fork_create' and matches_continuation(job, continuation_id)
            and attempt.get('id') == initialization_id and attempt.get('phase') == 'promote'):
        return attempt
    return None
