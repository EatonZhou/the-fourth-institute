from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from management_common.state.stream_sources import keyed
from management_common.state.registry import ObjectKind, StateDeclaration, Stream, StreamSource, Table

from management_common.state.derived import Reference

READING_REFERENCES = (
    Reference("paper.deep_read_jobs", "resident", "t.resident_id=d.resource_id"),
    Reference("paper.deep_read_jobs", "lineage", "t.lineage_id=d.resource_id"),
    Reference("paper.deep_read_jobs", "paper", "t.paper_id=d.resource_id"),
)

STATE = StateDeclaration(
    "paper",
    tables=(
        Table("paper.manifests", "business", "keep"),
        Table("paper.package_metadata", "business", "keep"),
        Table("paper.catalog_cache", "cache", "clear"),
        Table("paper.collector_jobs", "runtime", "clear"),
        Table("paper.curated_venues", "business", "keep"),
        Table("paper.deep_read_jobs", "runtime", "clear"),
        Table("paper.exp_jobs", "runtime", "clear"),
        Table("paper.notes", "business", "keep"),
        Table("paper.reviews", "business", "keep"),
        Table("paper.reader_attachment_heads", "business", "keep", ("signature",)),
        Table("paper.reader_annotation_scopes", "business", "keep"),
        Table("paper.reader_annotations", "business", "keep"),
        Table("paper.reader_translation_tasks", "cache", "clear"),
    ),
    references=READING_REFERENCES,
    objects=(ObjectKind("paper-collection", "paper.collector_jobs"),),
    streams=(Stream("paper-projection", "", "location"),
             Stream("review-projection", "", "review_id"),
             Stream("review-catalog", "", "paper_id")),
    stream_sources=(keyed("paper-projection", "paper.manifests", "location"),
                    keyed("review-projection", "paper.reviews", "review_id"),
                    StreamSource("review-catalog", "paper.reviews", "track_catalog_review")),
    tasks={
        'paper-translation': TaskKind("Web", timedelta(hours=18), active_merge_index="tasks_active_paper_translation"),
        'paper-collection': TaskKind("Web", timedelta(hours=18)),
        'paper-ccf': TaskKind("Web", timedelta(hours=18)),
        'paper-summary': TaskKind("Web", timedelta(hours=18)),
        'paper-assets': TaskKind("Web", timedelta(hours=18)),
        'paper-registration-draft': TaskKind("Web", timedelta(hours=18)),
        'paper-figure': TaskKind("Web", timedelta(hours=18)),
        'paper-deep-read': TaskKind("Web", timedelta(hours=18)),
        'paper-exp': TaskKind("Web", timedelta(hours=18)),
        'paper-review': TaskKind("Web", timedelta(hours=18)),
    },
)


def cleanup_deep_reads(objects, cause):
    from management_common.portal.database import portal_database
    from management_common.tasks import store
    from management_common.tasks.schema import task_table

    pending = []
    with portal_database(schema="paper").transaction() as conn:
        for rule in READING_REFERENCES:
            ids = [obj["resource_id"] for obj in objects if obj["kind"] == rule.kind]
            if not ids:
                continue
            source = "(SELECT %s::text AS kind, unnest(%s::text[]) AS resource_id)"
            busy = conn.execute(f"""SELECT r.job_id FROM deep_read_jobs r
                JOIN {task_table()} j ON j.kind='paper-deep-read' AND j.task_id=r.job_id
                WHERE j.ended_at IS NULL AND r.job_id IN
                    (SELECT t.job_id FROM deep_read_jobs t WHERE {rule.matches(source)})
                FOR UPDATE OF j""", (rule.kind, ids)).fetchall()
            for row in busy:
                pending.append(row["job_id"])
                store.request_cancel(conn, "paper-deep-read", row["job_id"])
            if not busy:
                rule.mutate(conn, source, (rule.kind, ids))
    if pending:
        raise RuntimeError("Waiting for deep reading tasks to finish cancellation: " + ", ".join(pending))
