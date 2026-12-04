"""Offline Paper conversion. The caller owns the database transaction and stops all writers.

migrate() only reads bundle files. compact_files() runs after the DB commit while
writers are still stopped. It verifies the imported task, generation and business facts.
"""

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path

from psycopg.types.json import Jsonb

from management_common.database.time import instant
from management_common.instance.locations import located_path
from management_common.location_records import located_record
from management_common.portal.database import _database_schema
from management_portal.features.paper import job_records
from management_portal.features.paper.records import _slugify


def _table(db, schema, name):
    qualified = f'"{_database_schema(schema)}".{name}'
    found = db.execute("SELECT to_regclass(%s) AS relation", (qualified,)).fetchone()
    return qualified if found["relation"] else None


def _columns(db, table):
    return {
        r["attname"]
        for r in db.execute(
            """SELECT attname FROM pg_attribute
        WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped""",
            (table,),
        )
    }


def _task(db, kind, identity):
    return db.execute(
        f"SELECT * FROM {job_records.tasks()} WHERE kind=%s AND task_id=%s FOR UPDATE",
        ("paper-" + kind, identity),
    ).fetchone()


def _copy(
    db,
    kind,
    identity,
    *,
    subject,
    actor,
    status,
    created,
    updated,
    error,
    facts,
    progress,
    result,
    cancelled=False,
):
    old = _task(db, kind, identity)
    if old and (
        old["owner_service"] != "Web"
        or old["subject"] not in ("", subject)
        or old["actor"] not in ("", actor)
    ):
        raise ValueError(f"Paper owner or subject mismatch: {kind}/{identity}")
    prior_facts = old["payload"] if old else {}
    for key in ("actor", "paper_id", "job_id"):
        if key in prior_facts and key in facts and prior_facts[key] != facts[key]:
            raise ValueError(f"Paper action identity mismatch: {kind}/{identity}")
    if "actor" in prior_facts and prior_facts["actor"] != actor:
        raise ValueError(f"Paper principal mismatch: {kind}/{identity}")
    created = instant(created) or (old and old["created_at"])
    updated = instant(updated)
    collector_end = (old and old["ended_at"]) or updated
    updated = updated or (old and old["updated_at"]) or created
    # Some early translation results have no timestamps on any source row.
    # Mark the missing evidence without treating them as newly started work.
    if not created:
        facts["original_clock_unknown"] = True
        created = updated or instant(0)
    updated = updated or created
    active = status in {"queued", "running", "expiring"}
    state = "queued" if active else job_records.TERMINAL.get(status, status)
    if state not in {"queued", "failed", "succeeded", "cancelled"}:
        raise ValueError(f"Unknown Paper status {status!r}: {kind}/{identity}")
    if active and old and old["state"] in {"failed", "succeeded", "cancelled"}:
        raise ValueError(
            f"Unfinished Paper record with finished task: {kind}/{identity}"
        )
    if active and old:
        state = old["state"]
    table = job_records.tasks()
    if not old:
        db.execute(
            f"""INSERT INTO {table}(kind,task_id,owner_service,payload,deadline_at,next_attempt_at)
            VALUES (%s,%s,'Web','{{}}',%s,%s)""",
            ("paper-" + kind, identity, created + timedelta(hours=18), created),
        )
    ended = None if active else updated
    if kind == "collection" and not active:
        # An admission or migration timestamp cannot prove the writer ended.
        ended = collector_end or instant(0)
    facts = {**prior_facts, **facts}
    written = db.execute(
        f"""UPDATE {table} SET subject=%s,actor=%s,payload=%s,progress=progress || %s,
        result_ref=result_ref || %s,state=%s,created_at=%s,updated_at=%s,ended_at=%s,last_error=%s,
        cancel_requested_at=CASE WHEN %s THEN coalesce(cancel_requested_at,%s) ELSE cancel_requested_at END,
        lease_owner=CASE WHEN %s THEN lease_owner END,lease_until=CASE WHEN %s THEN lease_until END
        WHERE kind=%s AND task_id=%s RETURNING state,actor,subject,payload,result_ref""",
        (
            subject,
            actor,
            Jsonb(facts),
            Jsonb(progress),
            Jsonb(result),
            state,
            created,
            updated,
            ended,
            error or (old["last_error"] if old else ""),
            cancelled,
            updated,
            active,
            active,
            "paper-" + kind,
            identity,
        ),
    ).fetchone()
    if (written["actor"], written["subject"], written["state"], written["payload"]) != (
        actor,
        subject,
        state,
        facts,
    ):
        raise ValueError(f"Paper history readback mismatch: {kind}/{identity}")


def _jobs(db):
    count = 0
    for name, kind in job_records.KINDS.items():
        table = _table(db, "paper", name)
        if not table or "status" not in _columns(db, table):
            continue
        db.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        for row in db.execute(f"SELECT * FROM {table} ORDER BY job_id"):
            job = row["job_id"]
            facts = {}
            if kind == "review":
                facts = {
                    k: row[k] for k in ("paper_title", "title") if row[k] is not None
                }
            if kind in {"review", "exp", "deep-read"}:
                column = {
                    "review": "process_owner",
                    "exp": "usage",
                    "deep-read": "resident_handoff",
                }[kind]
                data = dict(row[column] or {})
                handoff = (
                    data
                    if kind == "deep-read"
                    else dict(data.get("_job_execution") or {})
                )
                lease = handoff.pop("_execution_lease", None)
                if row["status"] == "running" and not lease and not handoff:
                    if kind == "deep-read" and not row.get("resident_input_message_id"):
                        handoff["_submission_started"] = True
                    else:
                        handoff["legacy_unconfirmed"] = True
                if kind == "review":
                    if handoff:
                        facts["handoff"] = {"_job_execution": handoff}
                elif data or handoff:
                    if kind == "exp":
                        if handoff or "_job_execution" in data:
                            data["_job_execution"] = handoff
                    else:
                        data = handoff
                    db.execute(
                        f"UPDATE {table} SET {column}=%s WHERE job_id=%s",
                        (Jsonb(data), job),
                    )
            progress = {
                dest: row[src]
                for src, dest in (("step", "step"), ("progress", "percent"))
                if row.get(src) is not None
            }
            result = {
                k: row[k]
                for k in ("analysis_path", "exp_path", "review_id", "result_path")
                if row.get(k)
            }
            if kind == "collection" and row.get("process_owner"):
                result["collector_process_owner"] = row["process_owner"]
            _copy(
                db,
                kind,
                job,
                subject=row.get("paper_id") or "",
                actor=row["created_by"] or "",
                status=row["status"],
                created=row["created_at"],
                updated=row["updated_at"],
                error=row["error"],
                facts=facts,
                progress=progress,
                result=result,
            )
            count += 1
        if kind == "review":
            db.execute(f"DROP TABLE {table}")
        else:
            fields = sorted(job_records.LIFECYCLE & _columns(db, table))
            db.execute(
                f"ALTER TABLE {table} "
                + ",".join("DROP COLUMN " + key for key in fields)
            )
    return count


def _translations(db):
    table = _table(db, "paper", "reader_translation_tasks")
    delivery = _table(db, "paper", "reader_translation_delivery")
    if not table or "status" not in _columns(db, table):
        if delivery:
            raise ValueError("Unexpected remaining translation delivery table")
        return 0
    db.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    if delivery:
        db.execute(f"LOCK TABLE {delivery} IN ACCESS EXCLUSIVE MODE")
        if db.execute(
            f"SELECT 1 FROM {delivery} d LEFT JOIN {table} r USING(task_id) WHERE r.task_id IS NULL LIMIT 1"
        ).fetchone():
            raise ValueError("Missing translation result for saved delivery")
    count = 0
    for row in db.execute(f"SELECT * FROM {table}"):
        identity = row["task_id"]
        state = (
            db.execute(
                f"SELECT * FROM {delivery} WHERE task_id=%s", (identity,)
            ).fetchone()
            if delivery
            else {}
        ) or {}
        descriptor, actor = row["payload"], row["requested_actor"]
        subject = ((descriptor.get("context") or {}).get("document") or {}).get(
            "paper_id", ""
        )
        facts = {"descriptor": descriptor}
        for key in ("request", "previous_request", "fallback_reason"):
            if state.get(key) is not None:
                facts[key] = state[key]
        for request in (facts.get("request"), facts.get("previous_request")):
            if request and request.get("actor") != actor:
                raise ValueError(
                    f"Translation execution principal mismatch: {identity}"
                )
        status = row["status"]
        if ((row["outcome"] or {}).get("error") or {}).get("code") == "cancelled":
            status = "cancelled"
        if not _task(db, "translation", identity):
            facts["legacy"] = True
        _copy(
            db,
            "translation",
            identity,
            subject=subject,
            actor=actor,
            status=status,
            created=state.get("started_at"),
            updated=None,
            error=row.get("error"),
            facts=facts,
            progress={
                k: state[k]
                for k in ("phase", "submitted", "google_request_ms")
                if state.get(k) is not None
            },
            result={"translation_id": identity},
            cancelled=state.get("cancel_requested", False),
        )
        count += 1
    db.execute(
        f"ALTER TABLE {table} DROP COLUMN status,DROP COLUMN error,DROP COLUMN lease_token,"
        "DROP COLUMN lease_until,DROP COLUMN requested_actor,DROP COLUMN payload"
    )
    if delivery:
        db.execute(f"DROP TABLE {delivery}")
    return count


def _files(db):
    registrations = _table(db, "resource_registry", "content_directory_records")
    if not registrations:
        return
    owners = db.execute(
        f"SELECT document_id,document_json FROM {registrations} WHERE collection='paper'"
    ).fetchall()
    registered = {owner["document_id"] for owner in owners}
    for owner in owners:
        paper = owner["document_id"]
        directories = located_record(owner["document_json"]).get("directories") or []
        if not directories:
            continue
        root = Path(located_path(directories[0]["path"]))
        runs = root / "runs"
        if runs.is_symlink() or root.is_symlink():
            raise ValueError(f"Linked Paper run directory: {paper}")
        if not runs.exists():
            continue
        manifest = json.loads((root / "manifest.json").read_text())
        if manifest.get("paper_id") != paper:
            raise ValueError(f"Paper package owner mismatch: {paper}")
        for path in sorted(runs.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Invalid Paper run file: {path.name}")
            job = json.loads(path.read_bytes())
            if not isinstance(job, dict) or "status" not in job:
                continue
            if not job.get("kind") and job.get("job_id"):
                # Early reading jobs omitted kind but stored their typed result field.
                results = [
                    kind
                    for field, kind in (
                        ("analysis_path", "deep-read"),
                        ("exp_path", "exp"),
                    )
                    if field in job
                ]
                # Jobs written before a result path existed still carry the writer's ID prefix.
                prefix = re.match(
                    r"^(?:dirtybase-paper-)?(assets|summary|deep-read|exp)-",
                    str(job["job_id"]),
                )
                if prefix and prefix[1] not in results:
                    results.append(prefix[1])
                if len(results) != 1:
                    raise ValueError(
                        f"Unrecognized Paper run kind: {paper}/{path.name}"
                    )
                job["kind"] = results[0]
            if job.get("kind") not in {"summary", "assets", "deep-read", "exp"}:
                continue
            identity = job.get("job_id")
            # Writers have used the literal ID, its slug and the underscore spelling.
            if (
                not isinstance(identity, str)
                or not identity
                or path.stem
                not in {
                    identity,
                    _slugify(identity),
                    _slugify(identity).replace("-", "_"),
                }
            ):
                raise ValueError(
                    f"Paper run file identity mismatch: {paper}/{path.name}"
                )
            subject = job.get("paper_id", paper)
            if any(
                ref != subject
                for ref in re.findall(r"paper_[a-f0-9]{12}(?![a-f0-9])", identity)
            ):
                raise ValueError(
                    f"Paper run ID refers to another Paper: {paper}/{path.name}"
                )
            if subject != paper:
                # Consolidated bundles can hold completed runs of retired Paper IDs.
                # Keep the recorded subject. A foreign active run cannot be dispatched.
                if (
                    subject in registered
                    or job["status"] not in job_records.TERMINAL
                    or not re.fullmatch(r"paper_[a-f0-9]{12}", subject)
                ):
                    raise ValueError(f"Paper run subject mismatch: {paper}/{path.name}")
                job["archived_in_paper"] = paper
            job["paper_id"] = subject
            yield subject, job, path


def _file_id(db, paper, job):
    identity = job.get("attempt_id") or job["job_id"]
    if job["kind"] in {"summary", "assets"} and not job.get("durable_task"):
        legacy = (
            "legacy-"
            + hashlib.sha256(json.dumps([paper, job["job_id"]]).encode()).hexdigest()
        )
        # The old offline inventory hashed the JSON pair (including its default
        # spacing/escaping). A retried asset may have the same job but a new attempt.
        old = _task(db, job["kind"], legacy)
        if old and old["payload"].get("attempt_id") == job.get("attempt_id"):
            if identity != legacy and _task(db, job["kind"], identity):
                raise ValueError(
                    f"Two tasks for the same Paper generation: {paper}/{identity}"
                )
            return legacy
    return identity


def _file_facts(job, row):
    from management_portal.features.paper.run_records import RUN_FIELDS

    if job["kind"] in {"deep-read", "exp"}:
        extra = {
            k: v
            for k, v in job.items()
            if k
            not in job_records.LIFECYCLE
            | {"runner", "runner_unit", "job_id", "paper_id", "kind"}
        }
        if isinstance(extra.get("resident_handoff"), dict):
            extra["resident_handoff"] = {
                k: v
                for k, v in extra["resident_handoff"].items()
                if k != "_execution_lease"
            }
        if not row or "historical_result" in row["payload"]:
            return {"historical_result": extra}
        # The typed result owns the terminal state. The projection can be older.
        return {
            "historical_action": {
                k: extra[k]
                for k in (
                    "execution_id",
                    "execution_namespace",
                    "resident_invocation",
                    "resident_message_id",
                    "resident_input_message_id",
                    "resident_reply_message_ids",
                    "resident_usage_message_id",
                    "provider_id",
                )
                if k in extra
            }
        }
    data = {k: v for k, v in job.items() if k not in RUN_FIELDS}
    if job["status"] == "skipped":
        data["skipped"] = True
    facts = {"paper_id": job["paper_id"], "job_id": job["job_id"], "run_data": data}
    for key in ("attempt", "created_at_ns", "retry_of"):
        if key in job:
            facts[key] = job[key]
    return facts


def _imported(row, job, facts):
    if not row:
        return False
    saved = row["payload"]
    subject = job["paper_id"]
    actor = job.get("actor") or job.get("created_by")
    if (
        row["owner_service"] != "Web"
        or row["subject"] not in ("", subject)
        or (actor and row["actor"] and actor != row["actor"])
    ):
        raise ValueError(f"Paper owner or subject mismatch: {job['job_id']}")
    for key in (
        "paper_id",
        "job_id",
        "attempt",
        "attempt_id",
        "created_at_ns",
        "retry_of",
    ):
        if key in saved and key in job and saved[key] != job[key]:
            raise ValueError(f"Paper generation mismatch: {job['job_id']} ({key})")
    if not any(
        key in saved for key in ("run_data", "historical_action", "historical_result")
    ):
        return False
    if "historical_action" not in facts:
        expected_state = job_records.TERMINAL.get(job["status"], job["status"])
        active = {"queued", "running", "expiring"}
        if row["state"] != expected_state and not (
            row["state"] in active and expected_state in active
        ):
            raise ValueError(f"Imported Paper outcome mismatch: {job['job_id']}")
    if row["subject"] != subject or any(
        key not in saved or saved[key] != value for key, value in facts.items()
    ):
        raise ValueError(f"Imported Paper facts mismatch: {job['job_id']}")
    return True


def _runs(db):
    count = 0
    seen = set()
    for paper, job, path in _files(db):
        kind = job["kind"]
        identity = _file_id(db, paper, job)
        if (kind, identity) in seen:
            raise ValueError(
                f"Multiple Paper files for the same task: {kind}/{identity}"
            )
        seen.add((kind, identity))
        previous = _task(db, kind, identity)
        facts = _file_facts(job, previous)
        if _imported(previous, job, facts):
            continue
        if "historical_action" in facts:
            db.execute(
                f"UPDATE {job_records.tasks()} SET payload=payload || %s WHERE kind=%s AND task_id=%s",
                (Jsonb(facts), "paper-" + kind, identity),
            )
        else:
            if (
                "historical_result" in facts
                and job["status"] not in job_records.TERMINAL
            ):
                raise ValueError(
                    f"Unfinished file without Paper business record: {identity}"
                )
            if "run_data" in facts and not previous:
                facts["legacy"] = True
            progress = {"step": job.get("step") or job["status"]}
            if "historical_result" in facts and job.get("progress") is not None:
                progress["percent"] = job["progress"]
            _copy(
                db,
                kind,
                identity,
                subject=paper,
                actor=job.get("actor")
                or job.get("created_by")
                or (previous and previous["actor"])
                or "",
                created=job.get("queued_at")
                or job.get("started_at")
                or job.get("created_at"),
                updated=job.get("finished_at") or job.get("updated_at"),
                status=job["status"],
                error=job.get("error") or "; ".join(map(str, job.get("errors") or [])),
                progress=progress,
                result={k: v for k, v in job.items() if k.endswith("_path") and v},
                facts=facts,
            )
        count += 1
    return count


def migrate(connection):
    with connection.transaction():
        # The core conversion only knows the kind. Existing Paper admissions
        # retain their authenticated actor and paper_id even after object removal.
        connection.execute(f"""UPDATE {job_records.tasks()} SET
            subject=COALESCE(NULLIF(subject,''),payload->>'paper_id',''),
            actor=COALESCE(NULLIF(actor,''),payload->>'actor','')
            WHERE owner_service='Web' AND starts_with(kind,'paper-') AND
            ((subject='' AND coalesce(payload->>'paper_id','')<>'') OR
             (actor='' AND coalesce(payload->>'actor','')<>''))""")
        return {
            "jobs": _jobs(connection),
            "translations": _translations(connection),
            "runs": _runs(connection),
        }


def compact_files(connection):
    """Call after committing migrate(). Safe to resume after a partial file pass."""
    from management_portal.runtime.shared_state import atomic_replace_json

    count = 0
    for paper, job, path in _files(connection):
        row = _task(connection, job["kind"], _file_id(connection, paper, job))
        if not _imported(row, job, _file_facts(job, row)):
            raise ValueError(f"Paper run has no imported facts: {paper}/{path.name}")
        keep = {
            k: v
            for k, v in job.items()
            if k.endswith("_path") or k in {"attempt_id", "attempt"}
        }
        if job.get("archived_in_paper"):
            keep["paper_id"] = paper
        atomic_replace_json(
            path, {"job_id": job["job_id"], "kind": job["kind"], **keep}
        )
        count += 1
    return count
