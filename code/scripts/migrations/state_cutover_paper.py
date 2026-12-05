"""Paper and research owner conversions inside the caller's stopped-writer transaction."""
from psycopg.types.json import Jsonb

from management_portal.features.projects.map_history import delta, replay
from management_portal.features.projects.map_store import empty_document


def migrate(conn):
    if conn.execute("SELECT 1 FROM paper.active_figure_papers LIMIT 1").fetchone():
        raise ValueError("Retired active figure table acquired data")
    conn.execute("DROP TABLE paper.active_figure_papers")
    conn.execute("""
        ALTER TABLE article.build_settings
          ALTER compiler DROP NOT NULL, ALTER primary_file DROP NOT NULL,
          ALTER use_project_latexmkrc DROP NOT NULL, ALTER shell_escape DROP NOT NULL,
          ALTER auto_compile DROP NOT NULL, ALTER compile_mode DROP NOT NULL,
          ALTER syntax_check DROP NOT NULL, ALTER error_handling DROP NOT NULL,
          ADD status text, ADD log text, ADD report_json jsonb;
        INSERT INTO article.build_settings(article_id,status,log,report_json)
          SELECT article_id,status,log,report_json FROM article.build_reports
          ON CONFLICT(article_id) DO UPDATE SET status=excluded.status,
             log=excluded.log,report_json=excluded.report_json;
        DROP TABLE article.build_reports;
        ALTER TABLE research_map.maps ADD lineage_id text, ADD installed_at timestamptz, ADD installed_by text;
        UPDATE research_map.maps m SET lineage_id=a.lineage_id,installed_by=a.installed_by,installed_at=a.installed_at
          FROM research_map.automation a WHERE a.project_id=m.project_id;
    """)
    if conn.execute("""SELECT 1 FROM research_map.automation a LEFT JOIN research_map.maps m USING(project_id)
                       WHERE m.lineage_id IS DISTINCT FROM a.lineage_id LIMIT 1""").fetchone():
        raise ValueError("Research automation has no matching map")
    conn.execute("DROP TABLE research_map.automation")
    conn.execute("ALTER TABLE research_map.revisions ADD delta jsonb")
    previous_project = None
    for project, revision, document in conn.execute(
            "SELECT project_id,revision,document FROM research_map.revisions ORDER BY project_id,revision"):
        if project != previous_project:
            previous_project, previous = project, empty_document()
        edit = delta(previous, document)
        if replay(previous, edit) != document:
            raise ValueError(f"Map revision cannot be reconstructed: {project}, {revision}")
        conn.execute("UPDATE research_map.revisions SET delta=%s WHERE project_id=%s AND revision=%s",
                     (Jsonb(edit), project, revision))
        previous = document
    conn.execute("ALTER TABLE research_map.revisions ALTER delta SET NOT NULL, DROP document")
    # Preserve accepted work and deadlines; classify only attempts already waiting
    # for another observation when the old scanner recorded no reason.
    conn.execute("""UPDATE business_tasks.tasks SET last_error=CASE
                    WHEN payload->>'legacy'='true' THEN 'Historical summary input awaits its original deadline'
                    ELSE 'Previous summary observation did not finish; awaiting next confirmation' END
                    WHERE kind='paper-summary' AND state='queued' AND ended_at IS NULL AND attempts>0
                      AND coalesce(last_error,'')=''""")
    migrate_reader(conn)
    migrate_runs(conn)
    migrate_deletions(conn)
    previous_path = conn.execute("SHOW search_path").fetchone()[0]
    migrate_streams(conn)
    conn.execute("SELECT set_config('search_path',%s,true)", (previous_path,))


RETIRED = {
    "article": ("build_reports",),
    "research_map": ("automation",),
    "paper": (
        "active_figure_papers", "reader_document_sources", "reader_attachment_versions",
        "reader_attachment_imports", "reader_open_intents", "reader_deletion_intents",
        "reader_annotation_operations", "reader_translation_keys", "reader_translation_operations",
        "review_catalog_changes", "review_catalog_clock", "review_projection_changes", "review_projection_clock",
    ),
    "script_runs": ("failure_episodes",),
    "service_invocations": ("service_run_fences", "service_search_heads"),
    "permission": ("paper_access_clock", "paper_access_changes"),
    "resource_release": ("paper_catalog_clock", "paper_catalog_changes", "paper_catalog_delivered"),
    "portal_ui": ("paper_bookmark_changes", "paper_bookmark_clocks"),
}


def verify(conn):
    for schema, tables in RETIRED.items():
        for table in tables:
            name = f"{schema}.{table}"
            if conn.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0]:
                raise ValueError(f"Retired relation remains: {name}")
    for query in (
        "SELECT report_json FROM article.build_settings LIMIT 0",
        "SELECT delta FROM research_map.revisions LIMIT 0",
        "SELECT lineage_id,installed_at,installed_by FROM research_map.maps LIMIT 0",
        "SELECT active_version,signature,deleting FROM paper.reader_attachment_heads LIMIT 0",
        "SELECT fence_reason FROM service_invocations.service_invocations LIMIT 0",
    ):
        conn.execute(query)
    for table, column in (("semantic_search.jobs","deleted"),("paper.collector_jobs","deleted"),
                          ("paper.reader_translation_tasks","publication_mode"),("research_map.revisions","document")):
        if conn.execute("""SELECT 1 FROM pg_attribute WHERE attrelid=%s::regclass
                             AND attname=%s AND NOT attisdropped""",(table,column)).fetchone():
            raise ValueError(f"Retired column remains: {table}.{column}")
    for table,names in (
        ("paper.reviews", ("changes_review_projection","track_catalog_review")),
        ("resource_release.resource_index_records", ("paper_catalog_delete","paper_catalog_insert","paper_catalog_update")),
        ("permission.scheme_entries", ("paper_access_grant_write","paper_access_grant_update")),
        ("permission.scheme_nodes", ("paper_access_path_insert","paper_access_path_delete","paper_access_path_update")),
    ):
        actual = {row[0] for row in conn.execute("""SELECT tgname FROM pg_trigger WHERE tgrelid=%s::regclass
                            AND tgdeferrable AND tginitdeferred AND tgenabled IN ('O','A')""",(table,))}
        if missing := set(names) - actual:
            raise ValueError(f"Missing deferred change triggers for {table}: {sorted(missing)}")
    if not conn.execute("""SELECT 1 FROM pg_constraint WHERE contype='f' AND convalidated
                    AND conrelid='paper.reader_annotations'::regclass
                    AND confrelid='paper.reader_annotation_scopes'::regclass""").fetchone():
        raise ValueError("The annotation owner foreign key is missing")
    if conn.execute("""SELECT FROM paper.reader_annotation_scopes WHERE attachment_version !~ '^[a-f0-9]{64}$'
                       UNION ALL SELECT FROM paper.reader_attachment_heads
                       WHERE active_version IS NOT NULL AND active_version !~ '^[a-f0-9]{64}$' LIMIT 1""").fetchone():
        raise ValueError("A document scope still refers to a non-digest version")
    if conn.execute("""SELECT FROM paper.reader_translation_tasks r JOIN business_tasks.tasks t
                      ON t.kind='paper-translation' AND t.task_id=r.task_id
                      WHERE t.merge_key IS DISTINCT FROM r.cache_key LIMIT 1""").fetchone():
        raise ValueError("A translation task has an incorrect merge key")


def migrate_reader(conn):
    # Only a completed import has a stable digest. An interrupted open is retried
    # from the registered PDF; prepared deletions still need a durable gate.
    conn.execute("""
        ALTER TABLE paper.reader_attachment_heads ADD signature text,
            ADD deleting boolean NOT NULL DEFAULT false;
        UPDATE paper.reader_attachment_heads h SET signature=s.signature
          FROM paper.reader_document_sources s WHERE h.paper_id=s.paper_id;
        UPDATE paper.reader_attachment_heads h SET signature=NULL
          FROM paper.reader_open_intents i WHERE h.paper_id=i.paper_id;
    """)
    if conn.execute("""SELECT 1 FROM paper.reader_attachment_heads h
        LEFT JOIN paper.reader_attachment_versions v ON v.paper_id=h.paper_id AND v.version_id=h.active_version
        WHERE h.active_version IS NOT NULL AND v.sha256 IS NULL LIMIT 1""").fetchone():
        raise ValueError("Current attachment has no digest")
    if conn.execute("""SELECT 1 FROM paper.reader_annotation_scopes s
        LEFT JOIN paper.reader_attachment_versions v ON v.paper_id=s.paper_id AND v.version_id=s.attachment_version
        WHERE v.sha256 IS NULL LIMIT 1""").fetchone():
        raise ValueError("Annotation scope has no version digest")
    conn.execute("""
        UPDATE paper.reader_annotation_scopes s SET attachment_version=v.sha256
          FROM paper.reader_attachment_versions v WHERE s.paper_id=v.paper_id AND s.attachment_version=v.version_id;
        UPDATE paper.reader_attachment_heads h SET active_version=v.sha256
          FROM paper.reader_attachment_versions v WHERE h.paper_id=v.paper_id AND h.active_version=v.version_id;
        ALTER TABLE paper.reader_attachment_heads DROP storage_key;
        INSERT INTO paper.reader_attachment_heads(paper_id,attachment_id,deleting)
          SELECT paper_id,replace(gen_random_uuid()::text,'-',''),true FROM paper.reader_deletion_intents
          WHERE state='prepared' ON CONFLICT(paper_id) DO UPDATE SET deleting=true;
        DROP TABLE paper.reader_document_sources,paper.reader_open_intents,paper.reader_deletion_intents,
          paper.reader_attachment_imports,paper.reader_attachment_versions,paper.reader_annotation_operations;
        UPDATE business_tasks.tasks t SET merge_key=r.cache_key FROM paper.reader_translation_tasks r
          WHERE t.task_id=r.task_id AND t.kind='paper-translation';
        CREATE UNIQUE INDEX IF NOT EXISTS tasks_active_paper_translation
          ON business_tasks.tasks(kind,merge_key) WHERE kind='paper-translation' AND ended_at IS NULL;
        CREATE INDEX IF NOT EXISTS translation_cache_key ON paper.reader_translation_tasks(cache_key);
    """)
    if conn.execute("""SELECT 1 FROM paper.reader_translation_tasks r JOIN business_tasks.tasks t
                       ON t.kind='paper-translation' AND r.task_id=t.task_id
                       WHERE r.publication_mode='verified' AND t.ended_at IS NULL LIMIT 1""").fetchone():
        raise ValueError("Verified translation experiment still has an active task")
    conn.execute("""ALTER TABLE paper.reader_translation_tasks DROP publication_mode;
                    DROP TABLE paper.reader_translation_operations,paper.reader_translation_keys""")


def migrate_streams(conn):
    from management_portal.features.paper.state_store import install_review_changes
    from management_portal.resources.resource_index_paper_changes import install as install_catalog
    from management_portal.permission_system.paper_catalog import DDL
    from management_common.state import changes
    # The common migration has already seeded every existing stream's floor.
    clocks = ("paper.review_catalog_clock", "paper.review_projection_clock",
              "resource_release.paper_catalog_clock", "permission.paper_access_clock")
    for stream, clock in zip(("review-catalog","review-projection","paper-catalog","paper-access"), clocks):
        floor = conn.execute("SELECT revision FROM portal_changes.changes WHERE stream=%s AND scope='' AND key=''",
                             (stream,)).fetchone()
        if not floor or floor[0] <= conn.execute(f"SELECT coalesce(max(revision),0) FROM {clock}").fetchone()[0]:
            raise ValueError(f"Shared stream floor for {stream} must exceed the old clock")
    conn.execute("SET LOCAL search_path TO paper, public")
    conn.execute("DROP TRIGGER track_review_projection ON reviews; DROP FUNCTION track_review_projection()")
    install_review_changes(conn)
    conn.execute("""DROP TABLE review_catalog_clock,review_catalog_changes,
                               review_projection_clock,review_projection_changes""")
    conn.execute("SET LOCAL search_path TO resource_release, public")
    install_catalog(conn)
    conn.execute("DROP TABLE paper_catalog_delivered,paper_catalog_clock,paper_catalog_changes")
    conn.execute("SET LOCAL search_path TO permission, public")
    conn.execute(DDL.format(s="permission",changes_schema=changes.schema()))
    conn.execute("DROP TABLE paper_access_changes,paper_access_clock")
    conn.execute("SET LOCAL search_path TO portal_ui, public")
    conn.execute("""DROP TRIGGER track_paper_bookmark ON favorites;
                    DROP FUNCTION track_paper_bookmark();
                    DROP TABLE paper_bookmark_changes,paper_bookmark_clocks""")


def migrate_deletions(conn):
    # Preserve deletion evidence before removing any visible object or old marker.
    from management_common.state import deletions
    for kind, relation, task_kind, key, title, project, owner in (
        ("search","semantic_search.jobs","semantic-search","current_task_id","j.query","j.project","coalesce(nullif(t.payload->>'creator',''),t.actor)"),
        ("paper-collection","paper.collector_jobs","paper-collection","job_id","j.direction","''","t.actor"),
    ):
        identity = "j.search_id" if kind == "search" else "j.job_id"
        rows = conn.execute(f"""SELECT {identity},{owner},t.updated_at,{title},{project}
                         FROM {relation} j LEFT JOIN business_tasks.tasks t
                         ON t.kind=%s AND t.task_id=j.{key} WHERE j.deleted""",(task_kind,)).fetchall()
        for rid, owner_id, when, label, project_id in rows:
            deletions.record(conn,kind,rid,deleted_by="",deleted_at=when,owner_id=owner_id or "",project_id=project_id or "",
                             title=label or rid,cause="historical-deletion:"+rid)
        if conn.execute(f"""SELECT 1 FROM {relation} j WHERE deleted AND NOT EXISTS (
                   SELECT FROM resource_registry.deleted_identities d WHERE d.kind=%s AND d.resource_id={identity}) LIMIT 1""",
                        (kind,)).fetchone():
            raise ValueError(f"Incomplete deletion history for {kind}")
        if conn.execute(f"""SELECT 1 FROM {relation} j JOIN business_tasks.tasks t
                         ON t.kind=%s AND t.task_id=j.{key} WHERE j.deleted AND t.ended_at IS NULL LIMIT 1""",
                        (task_kind,)).fetchone():
            raise ValueError(f"Deleted {kind} has unfinished work")
        conn.execute(f"DELETE FROM {relation} WHERE deleted")
        conn.execute(f"ALTER TABLE {relation} DROP deleted")


def migrate_runs(conn):
    conn.execute("""ALTER TABLE service_invocations.service_invocations ADD fence_reason text;
                    UPDATE service_invocations.service_invocations i SET fence_reason=f.reason
                    FROM service_invocations.service_run_fences f WHERE
                    (i.actor,i.surface,i.search_id,i.generation)=(f.actor,f.surface,f.search_id,f.generation)""")
    if conn.execute("""SELECT 1 FROM service_invocations.service_run_fences f
        LEFT JOIN service_invocations.service_invocations i USING(actor,surface,search_id,generation)
        JOIN semantic_search.jobs j ON j.surface=f.surface AND j.search_id=f.search_id
        JOIN business_tasks.tasks t ON t.kind='semantic-search' AND t.task_id=j.current_task_id
        WHERE i.search_id IS NULL AND NOT coalesce(j.deleted,false) AND t.cancel_requested_at IS NULL
        AND t.state NOT IN ('failed','cancelled') AND (t.payload->>'run_generation')::bigint=f.generation LIMIT 1""").fetchone():
        raise ValueError("An unprepared invocation still needs a durable cancellation")
    conn.execute("""DROP TABLE service_invocations.service_run_fences,service_invocations.service_search_heads;
          CREATE INDEX IF NOT EXISTS script_effect_runs ON script_runs.runs(lineage_id,effect_id,path);
          DROP TABLE script_runs.failure_episodes""")
