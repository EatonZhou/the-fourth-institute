"""Offline conversion of ResidentContext jobs and semantic search generations."""

from datetime import timedelta

from psycopg.types.json import Jsonb
from management_common import embedding_feature
from management_common.portal.database import _database_schema
from management_portal.resources import semantic_search_storage as searches
from management_portal.society_service.resident_context.tasks import SUMMARY, EMBEDDING


def _exists(c, name):
    return c.execute(
        "SELECT to_regclass(%s) IS NOT NULL AS present", (name,)
    ).fetchone()["present"]


def _insert(
    c,
    kind,
    identity,
    subject,
    payload,
    state,
    *,
    created,
    updated,
    due,
    deadline,
    actor="",
    progress=None,
    error="",
    attempts=0,
    holder=None,
    lease=None,
    result=None,
):
    # A preexisting ID here is a conflict. Re-running a committed migration
    # skips the retired source, so no historical task can be overwritten.
    c.execute(
        f"""INSERT INTO {_database_schema("business_tasks")}.tasks
        (kind,task_id,owner_service,subject,actor,payload,state,created_at,updated_at,ended_at,
         next_attempt_at,deadline_at,progress,last_error,attempts,lease_owner,lease_until,result_ref)
        VALUES (%s,%s,'SocietyService',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            kind,
            identity,
            subject,
            actor,
            Jsonb(payload),
            state,
            created,
            updated,
            updated if state in ("cancelled", "failed", "succeeded") else None,
            due,
            deadline,
            Jsonb(progress or {}),
            error,
            attempts,
            holder,
            lease,
            Jsonb(result or {}),
        ),
    )


def _residents(c, schema, now):
    embeddings_enabled = embedding_feature.enabled()
    converted = {}
    for kind, old in ((SUMMARY, "summary_jobs"), (EMBEDDING, "embedding_jobs")):
        source = f"{schema}.{old}"
        if not _exists(c, source):
            continue
        rows = c.execute(f"SELECT * FROM {source} ORDER BY resident_id").fetchall()
        for row in rows:
            resident, phase = row["resident_id"], row["status"]
            created, updated = row["created_at"], row["updated_at"]
            due = row["available_at"]
            deadline = max(now, due) + timedelta(days=7 if kind == SUMMARY else 1)
            state = {
                "queued": "queued",
                "retry": "queued",
                "ready": "queued",
                "claimed": "running",
                "preparing": "queued",
                "running": "queued",
                "failed": "failed",
            }[phase]
            payload = {"resident_id": resident, "reason": row["reason"]}
            progress = {"step": phase}
            error = row["last_error"]
            holder = lease = None
            if kind == SUMMARY:
                payload.update(mode=row["mode"], failed_source=row["failed_source"])
                if phase in ("ready", "claimed"):
                    if not row["evidence_json"]:
                        raise ValueError(
                            f"Missing evidence for {phase} summary {resident}"
                        )
                    payload["evidence"] = row["evidence_json"]
                    due = deadline
                if phase == "claimed":
                    if (
                        not row["claimed_by"]
                        or not row["claim_id"]
                        or not row["lease_until"]
                    ):
                        raise ValueError(f"Incomplete summary claim for {resident}")
                    holder, lease = row["claimed_by"], row["lease_until"]
                    progress["claim_id"] = row["claim_id"]
            if phase in ("preparing", "running"):
                error = error or "interrupted by task migration"
                due = now
            if kind == EMBEDDING and state == "queued" and not embeddings_enabled:
                # Legacy rows also acted as invalidation flags while embedding was disabled.
                # On enable, the owner compares the actual embedding model and source revision.
                progress["previous_updated_at"] = updated.isoformat()
                state, updated, due = "cancelled", now, now
                error = error or "Embedding disabled at migration"
            _insert(
                c,
                kind,
                resident + ":legacy",
                resident,
                payload,
                state,
                created=created,
                updated=updated,
                due=due,
                deadline=deadline,
                progress=progress,
                error=error,
                attempts=row["attempts"],
                holder=holder,
                lease=lease,
            )
        converted[kind] = len(rows)
        c.execute(f"DROP TABLE {source}")
    return converted


def _searches(c, schema, now):
    converted = 0
    columns = {
        r["column_name"]
        for r in c.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='jobs'",
            (schema,),
        )
    }
    source = f"{schema}.run_inputs"
    inputs = (
        {r["search_id"]: r["input_json"] for r in c.execute(f"SELECT * FROM {source}")}
        if _exists(c, source)
        else {}
    )
    if "status" in columns:
        c.execute(f"ALTER TABLE {schema}.jobs ADD COLUMN current_task_id text")
        for row in c.execute(
            f"SELECT * FROM {schema}.jobs ORDER BY search_id"
        ).fetchall():
            converted += 1
            subject = row["search_id"]
            generation = row["run_generation"] or 0
            identity = searches.task_id(subject, generation)
            created = row["created_at"] or row["updated_at"] or now
            start = row["refreshed_at"] or created
            updated = row["updated_at"] or start
            progress = {k: row[k] for k in searches.PROGRESS if row[k] is not None}
            payload = {
                "search_id": subject,
                "surface": row["surface"],
                "run_generation": generation,
                "search_created_at": created.isoformat(),
            }
            if row["refreshed_at"]:
                payload["refreshed_at"] = start.isoformat()
            frozen = inputs.get(subject)
            if frozen and frozen["identity"]["run_generation"] == generation:
                if (
                    frozen["identity"]["search_id"] != subject
                    or frozen["identity"]["surface"] != row["surface"]
                    or frozen["identity"]["created_by"] != row["created_by"]
                ):
                    raise ValueError(f"Search input identity mismatch for {subject}")
                payload["input"] = inputs.pop(subject)
            phase = "deleted" if row["deleted"] else row["status"] or "queued"
            state = {**searches.TERMINAL, "queued": "queued", "running": "queued"}[
                phase
            ]
            _insert(
                c,
                searches.KIND,
                identity,
                subject,
                payload,
                state,
                created=start,
                updated=updated,
                due=now,
                deadline=now + timedelta(days=1),
                actor=row["created_by"] or "",
                progress=progress,
                error=row["error"]
                or ("resuming interrupted search" if phase == "running" else ""),
                attempts=int(phase == "running"),
                result={"search_id": subject} if state == "succeeded" else {},
            )
            c.execute(
                f"UPDATE {schema}.jobs SET current_task_id=%s WHERE search_id=%s",
                (identity, subject),
            )
        removed = [
            "status",
            "run_generation",
            "created_by",
            "error",
            "created_at",
            "updated_at",
            "refreshed_at",
            *searches.PROGRESS,
        ]
        c.execute(
            f"ALTER TABLE {schema}.jobs ALTER COLUMN current_task_id SET NOT NULL,"
            + ",".join(f"DROP COLUMN {col}" for col in removed)
        )
        c.execute(
            f"CREATE INDEX IF NOT EXISTS search_surface ON {schema}.jobs(surface,search_id)"
        )
    for subject, frozen in inputs.items():
        identity = frozen["identity"]
        if identity["search_id"] != subject:
            raise ValueError(f"Search input identity mismatch for {subject}")
        generation = identity["run_generation"]
        payload = {
            "search_id": subject,
            "surface": identity["surface"],
            "run_generation": generation,
            "input": frozen,
        }
        _insert(
            c,
            searches.KIND,
            searches.task_id(subject, generation),
            subject,
            payload,
            "cancelled",
            created=now,
            updated=now,
            due=now,
            deadline=now,
            actor=identity["created_by"],
            error="search generation retired before migration",
        )
    if _exists(c, source):
        c.execute(f"DROP TABLE {source}")
    return converted + len(inputs)


def migrate(connection):
    with connection.transaction():
        now = connection.execute("SELECT transaction_timestamp() AS now").fetchone()[
            "now"
        ]
        counts = _residents(connection, _database_schema("resident_context"), now)
        counts[searches.KIND] = _searches(
            connection, _database_schema("semantic_search"), now
        )
        return counts
