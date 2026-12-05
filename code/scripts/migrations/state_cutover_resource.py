"""Offline Resource cutover; every phase participates in the caller's transaction."""

import re
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.state import deletions


def rel(domain, name):
    return sql.Identifier(_database_schema(domain), name).as_string()


def exists(c, t):
    return (
        c.execute("SELECT to_regclass(%s) AS relation", (t,)).fetchone()["relation"]
        is not None
    )


def columns(c, t):
    return {
        r["attname"]
        for r in c.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped",
            (t,),
        )
    }


def prepare_deletions(conn):
    with conn.cursor(row_factory=dict_row) as c:
        t = deletions.table()
        c.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                sql.Identifier(_database_schema("resource_registry"))
            )
        )
        if exists(c, t) and "kind" not in columns(c, t):
            c.execute(f"LOCK TABLE {t} IN ACCESS EXCLUSIVE MODE")
            key = c.execute(
                "SELECT conname FROM pg_constraint WHERE conrelid=%s::regclass AND contype='p'",
                (t,),
            ).fetchone()
            c.execute(
                sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                    sql.SQL(t), sql.Identifier(key["conname"])
                )
            )
            c.execute(f"""ALTER TABLE {t} ADD kind text, ADD title text NOT NULL DEFAULT '',
                ADD parent_id text NOT NULL DEFAULT '',ADD project_id text NOT NULL DEFAULT '',ADD owner_id text NOT NULL DEFAULT '',
                ADD deleted_at timestamptz, ADD deleted_by text NOT NULL DEFAULT '',ADD cause text""")
            c.execute(f"""UPDATE {t} SET kind=coalesce(substring(resource_id from '^([a-z][a-z_0-9]*)_[0-9a-f]{{12}}$'),'project'),
                cause='legacy-deletion:'||resource_id""")
            c.execute(
                f"ALTER TABLE {t} ALTER kind SET NOT NULL,ALTER cause SET NOT NULL,ADD PRIMARY KEY(kind,resource_id)"
            )
        deletions.initialize(c)


def _registrations(c):
    old = rel("resource_release", "resource_registration_operations")
    if not exists(c, old):
        return
    t = rel("business_tasks", "tasks")
    from management_portal.resources.lifecycle_tasks import registration_evidence

    c.execute(f"LOCK TABLE {old} IN ACCESS EXCLUSIVE MODE")
    for row in c.execute(f"SELECT * FROM {old} ORDER BY operation_id").fetchall():
        key, rid = row["operation_id"], row["resource_id"]
        job = c.execute(
            f"SELECT * FROM {t} WHERE kind='resource-registration' AND task_id=%s FOR UPDATE",
            (key,),
        ).fetchone()
        facts = {
            k: row[k]
            for k in ("scope_id", "resource_id", "resource_type", "fingerprint")
        }
        if job and (
            job["subject"] not in ("", rid)
            or job["actor"] not in ("", row["actor"])
            or job["payload"] not in ({}, facts)
        ):
            raise ValueError(f"Conflicting registration identity {key}")
        if row["deleted"]:
            c.execute(
                f"""INSERT INTO {deletions.table()}(kind,resource_id,cause) VALUES(%s,%s,%s)
                ON CONFLICT(kind,resource_id) DO NOTHING""",
                (row["resource_type"], rid, "legacy-deletion:" + rid),
            )
        if row["completed"]:
            state = "succeeded"
        elif row["failed"] or row["review_required"] or row["deleted"]:
            state = "failed"
        elif job and job["state"] in ("failed", "cancelled"):
            state = job["state"]
        elif job and job["state"] in ("queued", "running", "expiring"):
            state = job["state"]
        else:
            state = "failed"
        reason = row["last_registration_error"] or (job or {}).get("last_error") or ""
        if state == "failed" and not reason:
            evidence = registration_evidence(c, row)
            reason = (
                "Registration requires owner review: " + ", ".join(evidence)
                if evidence
                else "Registration expired without owner"
            )
        if not job:
            c.execute(
                f"""INSERT INTO {t}(kind,task_id,owner_service,actor,subject,payload,state,last_error,
                created_at,updated_at,deadline_at,ended_at)
                VALUES('resource-registration',%s,'ResourceService',%s,%s,%s,%s,%s,%s,now(),%s+interval '1 day',now())""",
                (
                    key,
                    row["actor"],
                    rid,
                    Jsonb(facts),
                    state,
                    reason,
                    row["created_at"],
                    row["created_at"],
                ),
            )
        else:
            terminal = state in ("succeeded", "failed", "cancelled")
            c.execute(
                f"""UPDATE {t} SET subject=%s,actor=%s,payload=%s,state=%s,last_error=%s,
                created_at=%s,ended_at=CASE WHEN %s THEN coalesce(ended_at,now()) END,
                lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
                lease_until=CASE WHEN %s THEN NULL ELSE lease_until END
                WHERE kind='resource-registration' AND task_id=%s""",
                (
                    rid,
                    row["actor"],
                    Jsonb(facts),
                    state,
                    reason,
                    row["created_at"],
                    terminal,
                    terminal,
                    terminal,
                    key,
                ),
            )
    if c.execute(f"""SELECT 1 FROM {old} o WHERE NOT EXISTS(SELECT 1 FROM {t} t WHERE
            t.kind='resource-registration' AND t.task_id=o.operation_id AND t.subject=o.resource_id AND t.actor=o.actor
            AND t.payload->>'fingerprint'=o.fingerprint AND t.payload->>'scope_id'=o.scope_id) LIMIT 1""").fetchone():
        raise ValueError("Unmapped registration reservation")
    c.execute(f"DROP TABLE {old}")


def _merge_metadata(c):
    workspace = rel("workspace", "workspaces")
    old = rel("workspace", "workspace_registrants")
    if exists(c, workspace):
        c.execute(
            f"ALTER TABLE {workspace} ADD COLUMN IF NOT EXISTS created_by text, ADD COLUMN IF NOT EXISTS created_for text"
        )
    if exists(c, old):
        c.execute(f"""UPDATE {workspace} w SET created_by=r.created_by,created_for=r.created_for FROM {old} r
            WHERE w.workspace_id=r.workspace_id AND w.deleted_at IS NULL AND w.created_by IS NULL""")
        if c.execute(f"""SELECT 1 FROM {old} r JOIN {workspace} w USING(workspace_id) WHERE w.deleted_at IS NULL
            AND (w.created_by,w.created_for) IS DISTINCT FROM (r.created_by,r.created_for)""").fetchone():
            raise ValueError("Conflicting Workspace registrant")
        c.execute(f"DROP TABLE {old}")
    source = rel("templates", "builtin_template_sources")
    old = rel("templates", "installed_builtins")
    if exists(c, source):
        c.execute(
            f"ALTER TABLE {source} ADD COLUMN IF NOT EXISTS installed_at timestamptz"
        )
        if exists(c, old):
            c.execute(
                f"UPDATE {source} s SET installed_at=i.installed_at FROM {old} i WHERE i.builtin_key=s.builtin_key AND s.installed_at IS NULL"
            )
            if c.execute(f"""SELECT 1 FROM {old} i JOIN {rel("templates", "templates")} t USING(builtin_key)
                WHERE NOT EXISTS(SELECT 1 FROM {source} s WHERE s.builtin_key=i.builtin_key)""").fetchone():
                raise ValueError("Active installed template has no restore source")
            c.execute(f"DROP TABLE {old}")
        c.execute(
            f"ALTER TABLE {source} ALTER installed_at SET DEFAULT CURRENT_TIMESTAMP"
        )
    old = rel("resource_registry", "device_revision")
    if exists(c, old):
        c.execute(f"""INSERT INTO {rel("resource_registry", "registry_collections")} AS t (collection,revision)
            SELECT 'device',revision FROM {old} ON CONFLICT(collection) DO UPDATE SET revision=greatest(t.revision,excluded.revision)""")
        c.execute(f"DROP TABLE {old}")


def _check_backend_directory_boundary(c):
    # The backend resource describes billing identity and use scope. The
    # credential and any files belong to ExecutionService. Do not retire a
    # directory protection that disagrees with that ownership.
    for name in ("directory_dependencies", "directory_dependency_dirty"):
        table = rel("directory_lifecycle", name)
        if exists(c, table) and c.execute(
            f"SELECT 1 FROM {table} WHERE kind='resource' AND starts_with(object_id, 'aibackend:') LIMIT 1"
        ).fetchone():
            raise ValueError("AI backend has an unresolved directory dependency")


def _verify_registry_directory_guards(c):
    state = rel("directory_lifecycle", "directory_dependency_state")
    if not exists(c, state) or not c.execute(
        f"SELECT 1 FROM {state} WHERE singleton AND ready"
    ).fetchone():
        return
    from management_portal.resources.registry_directory_records import COLLECTIONS
    from management_portal.resources.registry_store import collection_groups

    for name, _ in collection_groups(COLLECTIONS):
        owner = rel("resource_registry", name)
        if exists(c, owner) and not c.execute(
            """SELECT 1 FROM pg_trigger g JOIN pg_proc p ON p.oid=g.tgfoid
               JOIN pg_namespace n ON n.oid=p.pronamespace
               WHERE g.tgrelid=to_regclass(%s) AND g.tgname='directory_dependency_guard'
                 AND g.tgenabled IN ('O','A') AND g.tgtype=29 AND NOT g.tgisinternal
                 AND n.nspname=%s AND p.proname='guard_resource'""",
            (owner, _database_schema("directory_lifecycle")),
        ).fetchone():
            raise ValueError("Missing registered directory owner's guard: " + owner)


def _complete_feature_projection(c):
    from management_portal.resources.registry_import import create_record_table
    from management_portal.resources.registry_store import feature_registry_owners, replace_current_owner_view

    schema = _database_schema("resource_registry")
    for _, owner in feature_registry_owners():
        # Older releases installed this private Home Report table only on demand.
        table = owner["tables"].get("explanation_media_job")
        if table and not exists(c, rel("resource_registry", table)):
            create_record_table(c, schema, "explanation_media_job", table)
    replace_current_owner_view(c, schema)


def _registry(c):
    s = "resource_registry"
    old = rel(s, "registry_documents")
    view = rel(s, "current_resource_documents")
    has_registry = exists(c, view) or exists(c, rel(s, "registry_collections"))
    if exists(c, old) or has_registry:
        _check_backend_directory_boundary(c)
        from management_portal.resources.registry_import import create_record_table

        target = create_record_table(c, _database_schema(s), "aibackend", "aibackend_records")
    if exists(c, old):
        # Installed after the fixed candidate was forked. This collection is the
        # Resource owner's use-scope authority, including the original grantees.
        c.execute(f"LOCK TABLE {old},{target} IN ACCESS EXCLUSIVE MODE")
        if c.execute(
            f"SELECT 1 FROM {old} WHERE collection<>'aibackend' LIMIT 1"
        ).fetchone():
            raise ValueError(
                "Unassigned resource registry documents require owner mapping"
            )
        c.execute(f"""INSERT INTO {target}(collection,document_id,revision,document_json)
            SELECT collection,document_id,revision,document_json FROM {old} ON CONFLICT DO NOTHING""")
        if c.execute(f"""SELECT 1 FROM {old} o LEFT JOIN {target} t USING(collection,document_id)
            WHERE (t.revision,t.document_json) IS DISTINCT FROM (o.revision,o.document_json) LIMIT 1""").fetchone():
            raise ValueError("Conflicting AI backend use scope or source revision")
    archive = rel(s, "deliverable_records")
    if exists(c, archive):
        c.execute(f"""INSERT INTO {deletions.table()}(kind,resource_id,title,owner_id,project_id,deleted_at,deleted_by,cause)
            SELECT 'deliverable',document_id,coalesce(document_json->>'title',''),
                coalesce(nullif(document_json->>'resident_id',''),nullif(document_json->>'author_id',''),document_json->>'created_by',''),
                coalesce(document_json->>'project_id',''),statement_timestamp(),current_user,'state-cutover-retire-deliverables'
            FROM {archive} ON CONFLICT(kind,resource_id) DO UPDATE SET
            title=CASE WHEN deleted_identities.title='' THEN excluded.title ELSE deleted_identities.title END""")
        if c.execute(f"""SELECT 1 FROM {archive} a WHERE NOT EXISTS (SELECT 1 FROM {deletions.table()}
                WHERE kind='deliverable' AND resource_id=a.document_id)""").fetchone():
            raise ValueError("Unmapped deliverable")
        index = rel("resource_release", "resource_index_records")
        if exists(c, index):
            c.execute(f"""DELETE FROM {index} i USING {archive} d
                WHERE i.resource_id=d.document_id AND i.record_json->>'resource_type'='deliverable'""")

    view = rel(s, "current_resource_documents")
    if exists(c, view):
        removed = {
            "registry_documents",
            "deliverable_records",
            "deliverable_revision_records",
            "project_deletion_records",
            "project_instance_history_records",
            "retired_creation_records",
            "domain_quarantine_records",
            "domain_tombstone_records",
        }
        refs = c.execute(
            """SELECT DISTINCT n.nspname AS schema, t.relname AS name FROM pg_rewrite r JOIN pg_depend d
            ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid JOIN pg_class t ON d.refclassid='pg_class'::regclass
            AND t.oid=d.refobjid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE r.ev_class=%s::regclass
            AND t.oid<>r.ev_class ORDER BY 1,2""",
            (view,),
        ).fetchall()
        parts = [
            sql.SQL(
                "SELECT collection,document_id,revision,document_json FROM {}"
            ).format(sql.Identifier(r["schema"], r["name"]))
            for r in refs
            if r["name"] not in removed
        ]
        if exists(c, rel(s, "aibackend_records")) and "aibackend_records" not in {
            r["name"] for r in refs
        }:
            parts.append(
                sql.SQL(
                    "SELECT collection,document_id,revision,document_json FROM {}"
                ).format(sql.SQL(rel(s, "aibackend_records")))
            )
        if not parts:
            raise ValueError(
                "Current resource view requires authoritative owner tables"
            )
        c.execute(
            sql.SQL("CREATE OR REPLACE VIEW {} AS ").format(sql.SQL(view))
            + sql.SQL(" UNION ALL ").join(parts)
        )
    marker = rel(s, "creation_receipt_transfer")
    if (
        exists(c, marker)
        and c.execute(
            f"SELECT 1 FROM {marker} WHERE phase IS DISTINCT FROM 'retired' LIMIT 1"
        ).fetchone()
    ):
        raise ValueError("Creation receipt transfer is still active")
    for name in (
        "registry_documents",
        "registry_meta",
        "creation_receipt_transfer",
        "tool_revisions",
        "deliverable_revision_records",
        "deliverable_records",
        "project_deletion_records",
        "project_instance_history_records",
        "retired_creation_records",
        "domain_tombstone_records",
        "domain_quarantine_records",
    ):
        c.execute(f"DROP TABLE IF EXISTS {rel(s, name)}")
    # The deletion ledger can be migrated before the registry is installed.
    if has_registry:
        _complete_feature_projection(c)


def migrate(conn):
    if conn.autocommit and conn.info.transaction_status.name == "IDLE":
        raise ValueError("Resource migration requires caller-owned transaction")
    prepare_deletions(conn)
    with conn.cursor(row_factory=dict_row) as c:
        _registrations(c)
        _merge_metadata(c)
        _workspace_markers(c)
        _projections(c)
        _project_history(c)
        _retired_creations(c)
        _registry(c)
        _retire_aliases(c)
        _receipts(c)
        _index_metadata(c)
        _workspaces(c)
        _historical_cleanup(c)
        _freeze_cleanup_routes(c)
        _directories(c)
        marker = rel("directory_lifecycle", "directory_schema_migrations")
        if exists(c, marker):
            if c.execute(
                f"SELECT 1 FROM {marker} WHERE key NOT IN ('ownership_v1','ownership_locations_v1') LIMIT 1"
            ).fetchone():
                raise ValueError("Unrecognized directory migration marker")
            c.execute(f"DROP TABLE {marker}")


def verify(conn):
    with conn.cursor(row_factory=dict_row) as c:
        if not {
            "kind",
            "cause",
            "resource_id",
            "deleted_by",
            "deleted_at",
            "owner_id",
            "parent_id",
            "project_id",
            "title",
        } <= columns(c, deletions.table()):
            raise ValueError("Incomplete deletion boundary")
        view = rel("resource_registry", "current_resource_documents")
        if exists(c, view):
            target = rel("resource_registry", "aibackend_records")
            if not c.execute(
                """SELECT 1 FROM pg_rewrite r JOIN pg_depend d
                   ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
                   WHERE r.ev_class=to_regclass(%s) AND d.refclassid='pg_class'::regclass
                     AND d.refobjid=to_regclass(%s) LIMIT 1""", (view, target)
            ).fetchone():
                raise ValueError("Current resource view does not read the AI backend owner")
            _check_backend_directory_boundary(c)
            _verify_registry_directory_guards(c)
        for obj in (
            "resource_release.resource_registration_operations",
            "resource_registry.registry_documents",
            "resource_registry.registry_meta",
            "resource_registry.creation_receipt_transfer",
            "resource_registry.device_revision",
            "resource_registry.tool_revisions",
            "templates.installed_builtins",
            "workspace.workspace_registrants",
            "resource_registry.deliverable_records",
            "resource_registry.deliverable_revision_records",
            "resource_registry.content_change_pins",
            "resource_registry.content_change_retention",
            "directory_deletion.claims",
            "directory_retention.artifacts",
            "resource_content_changes.content_changes",
            "resource_release.resource_index_meta",
            "directory_lifecycle.directory_schema_migrations",
            "directory_lifecycle.identity_retirements",
            "resource_registry.retired_creation_records",
            "resource_registry.project_deletion_records",
            "resource_registry.project_instance_history_records",
            "resource_registry.domain_tombstone_records",
            "resource_registry.domain_quarantine_records",
        ):
            if exists(c, rel(*obj.split("."))):
                raise ValueError("Retired table remains: " + obj)
        workspace = rel("workspace", "workspaces")
        if exists(c, workspace):
            if {"deleted_at", "deleted_by"} & columns(c, workspace):
                raise ValueError("Obsolete Workspace deletion columns")
            if c.execute(f"""SELECT 1 FROM {workspace} w JOIN {deletions.table()} d
                    ON d.kind='workspace' AND d.resource_id=w.workspace_id LIMIT 1""").fetchone():
                raise ValueError("Deleted Workspace remains live")
        if c.execute(
            f"SELECT 1 FROM {deletions.table()} WHERE kind='' OR cause='' LIMIT 1"
        ).fetchone():
            raise ValueError("Deletion identity or operation is empty")


def _retire_aliases(c):
    for legacy, target, name in (
        ("directory_deletion", "directory_lifecycle", "claims"),
        ("directory_retention", "directory_lifecycle", "artifacts"),
        ("resource_content_changes", "resource_registry", "content_changes"),
    ):
        view = rel(legacy, name)
        if exists(c, view):
            refs = c.execute(
                """SELECT DISTINCT t.oid=to_regclass(%s) AS owner_relation, v.relkind
                FROM pg_class v JOIN pg_rewrite r ON r.ev_class=v.oid JOIN pg_depend d
                  ON d.objid=r.oid AND d.classid='pg_rewrite'::regclass
                JOIN pg_class t ON t.oid=d.refobjid AND d.refclassid='pg_class'::regclass
                WHERE v.oid=to_regclass(%s) AND t.oid<>v.oid""",
                (rel(target, name), view),
            ).fetchall()
            if (
                len(refs) != 1
                or refs[0]["relkind"] != "v"
                or not refs[0]["owner_relation"]
            ):
                raise ValueError("Unrecognized storage alias: " + view)
            c.execute(f"DROP VIEW {view}")
        # RESTRICT makes an unexpected relation or function abort the transaction.
        c.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} RESTRICT").format(
                sql.Identifier(_database_schema(legacy))
            )
        )


def _receipts(c):
    changes = rel("resource_registry", "content_changes")
    retention = rel("resource_registry", "content_change_retention")
    pins = rel("resource_registry", "content_change_pins")
    jobs = rel("business_tasks", "tasks")
    if exists(c, changes):
        if exists(c, retention):
            c.execute(f"""DELETE FROM {changes} ch USING {retention} receipt WHERE ch.change_id=receipt.change_id
                AND receipt.committed_at IS NOT NULL AND nullif(receipt.message_id,'') IS NOT NULL""")
        if exists(c, jobs):
            c.execute(f"""DELETE FROM {changes} ch USING {jobs} job WHERE job.kind='society.resident_terminal'
                AND job.state IN ('succeeded','failed','cancelled') AND job.payload->>'observer'='resource_changes'
                AND job.payload->>'execution_id'=ch.execution_id AND job.payload->'fact'->>'resident_id'=ch.actor""")
        executions = rel("agent", "executions")
        artifacts = rel("agent", "agent_artifacts")
        if exists(c, executions) and exists(c, artifacts):
            # Matches turn_artifacts.segment_id. A clipped diff still has its
            # durable card. The operation PK avoids scanning the artifact history.
            c.execute(f"""DELETE FROM {changes} ch USING {executions} e, {artifacts} a
                WHERE (e.execution_id,e.agent_id)=(ch.execution_id,ch.actor)
                  AND e.status IN ('completed','failed','cancelled')
                  AND a.operation_id = 'segment_'||substr(encode(sha256(convert_to(
                    'resource-changes:'||ch.execution_id||':'||ch.actor,'UTF8')),'hex'),1,24)
                  AND (a.execution_id,a.agent_id)=(ch.execution_id,ch.actor)
                  AND a.kind='artifact' AND a.content->>'type'='resource_changes'
                  AND a.content->>'execution_id'=ch.execution_id
                  AND a.content->>'segment_id'=a.operation_id""")
            # Missing card and missing confirmation work: keep the actual input
            # and schedule exactly the same permanent operation as the live owner.
            if exists(c, jobs):
                from management_common.tasks import store
                from management_portal.society_service.terminal_outbox import _task_id

                remaining = c.execute(f"""SELECT DISTINCT ch.execution_id,ch.actor FROM {changes} ch
                    JOIN {executions} e ON (e.execution_id,e.agent_id)=(ch.execution_id,ch.actor)
                    WHERE e.status IN ('completed','failed','cancelled')""").fetchall()
                for row in remaining:
                    execution, actor = row["execution_id"], row["actor"]
                    key = _task_id(execution, "resource_changes", {})
                    stored = store.read_task(c, "society.resident_terminal", key)
                    if stored is None:
                        store.enqueue(
                            c.connection,
                            kind="society.resident_terminal",
                            task_id=key,
                            subject=actor,
                            actor="",
                            payload={
                                "execution_id": execution,
                                "observer": "resource_changes",
                                "fact": {"resident_id": actor},
                            },
                        )
                    elif stored["subject"] != actor:
                        raise ValueError("Terminal confirmation target changed: " + key)
                    elif stored["state"] in ("succeeded", "failed", "cancelled"):
                        c.execute(
                            f"DELETE FROM {changes} WHERE (execution_id,actor)=(%s,%s)",
                            (execution, actor),
                        )
    for t in (pins, retention):
        if exists(c, t) and not exists(c, changes):
            raise ValueError("Missing owner for content change receipts")
        c.execute(f"DROP TABLE IF EXISTS {t}")
    if exists(c, jobs):
        c.execute(f"""UPDATE {jobs} SET payload=payload #- '{{change,before,text}}' #- '{{change,after,text}}'
            WHERE kind='resource-file-change' AND state IN ('succeeded','failed','cancelled') AND
            (payload #> '{{change,before,text}}' IS NOT NULL OR payload #> '{{change,after,text}}' IS NOT NULL)""")


def _index_metadata(c):
    adapters = rel("resource_release", "resource_index_adapters")
    meta = rel("resource_release", "resource_index_meta")
    if not exists(c, adapters):
        if exists(c, meta):
            raise ValueError("Resource index adapter authority missing")
        return
    c.execute(
        f"ALTER TABLE {adapters} ADD COLUMN IF NOT EXISTS content_changed_at text NOT NULL DEFAULT '', ALTER status_json DROP NOT NULL"
    )
    if exists(c, meta):
        # last_success_at is a content change only when that very scan changed records.
        c.execute(f"""UPDATE {adapters} SET content_changed_at=status_json->>'last_success_at',
            status_json=jsonb_set(status_json,'{{last_content_change}}',status_json->'last_success_at')
            WHERE content_changed_at='' AND nullif(status_json->>'last_success_at','') IS NOT NULL AND
             EXISTS(SELECT 1 FROM jsonb_each_text(status_json->'last_changes') AS k(key,value)
               WHERE key IN ('added_count','updated_count','deleted_count') AND value::bigint>0)""")
        c.execute(f"DROP TABLE {meta}")


def _workspace_markers(c):
    t = rel("workspace", "workspaces")
    if "deleted_at" not in columns(c, t):
        return
    registry = deletions.table()
    c.execute(f"LOCK TABLE {t} IN ACCESS EXCLUSIVE MODE")
    c.execute(f"""INSERT INTO {registry} AS d
        (kind,resource_id,title,owner_id,deleted_at,deleted_by,cause)
        SELECT 'workspace',workspace_id,coalesce(title,''),coalesce(owner_id,''),deleted_at,
            coalesce(deleted_by,''),'legacy-deletion:'||workspace_id FROM {t} WHERE deleted_at IS NOT NULL
        ON CONFLICT(kind,resource_id) DO UPDATE SET
          title=CASE WHEN d.title='' THEN excluded.title ELSE d.title END,
          owner_id=CASE WHEN d.owner_id='' THEN excluded.owner_id ELSE d.owner_id END,
          deleted_by=CASE WHEN d.deleted_by='' THEN excluded.deleted_by ELSE d.deleted_by END,
          deleted_at=coalesce(d.deleted_at,excluded.deleted_at)""")
    if c.execute(f"""SELECT 1 FROM {t} w JOIN {registry} d ON d.kind='workspace' AND d.resource_id=w.workspace_id
        WHERE w.deleted_at IS NULL OR w.deleted_at IS DISTINCT FROM d.deleted_at OR
        coalesce(w.deleted_by,'')<>'' AND w.deleted_by<>d.deleted_by LIMIT 1""").fetchone():
        raise ValueError("Active or conflicting Workspace has a deletion record")


def _workspaces(c):
    t = rel("workspace", "workspaces")
    if "deleted_at" not in columns(c, t):
        return
    if c.execute(
        """SELECT 1 FROM pg_constraint WHERE confrelid=to_regclass(%s) AND
            conrelid<>to_regclass(%s) AND contype='f' LIMIT 1""",
        (t, t),
    ).fetchone():
        raise ValueError("Remove external Workspace foreign keys before hard deletion")
    if c.execute(
        """SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s) AND tgfoid IN (SELECT oid FROM pg_proc WHERE proname='workspace_deleted_bindings')
            AND NOT tgisinternal""",
        (t,),
    ).fetchone():
        raise ValueError("Society Workspace binding trigger must be retired first")
    for row in c.execute(
        """SELECT p.proname,p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname=%s AND p.proname IN ('workspace_binding_active_v2','workspace_binding_move_v3')""",
        (_database_schema("society"),),
    ).fetchall():
        if re.search(r"workspaces[^;]+?deleted_at", row["prosrc"], re.I | re.S):
            raise ValueError(
                "Retarget indirect Workspace reference in " + row["proname"]
            )
    if exists(c, rel("directory_lifecycle", "directory_dependencies")):
        from management_common.directory.dependencies import install_source_guard
        from psycopg.rows import tuple_row

        with c.connection.cursor(row_factory=tuple_row) as cur:
            install_source_guard(
                cur,
                table=t,
                kind="workspace",
                key="workspace_id",
                watched=["path", "owner_id"],
            )
    c.execute(f"DELETE FROM {t} WHERE deleted_at IS NOT NULL")
    c.execute(f"ALTER TABLE {t} DROP COLUMN deleted_at, DROP COLUMN deleted_by")
    if "path" in columns(c, t):
        c.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS workspaces_live_path_idx ON {t}(path)"
        )


def _kind(identity):
    match = re.fullmatch(r"([a-z][a-z_0-9]*)_[0-9a-f]{12}", identity)
    return match[1] if match else "project"


def _project_history(c):
    from management_portal.resources.project_deletion_effects import _effects
    from management_common.tasks.schema import schema

    jobs = schema() + ".tasks"
    for source, active in (
        ("project_deletion_records", True),
        ("project_instance_history_records", False),
    ):
        old = rel("resource_registry", source)
        if not exists(c, old):
            continue
        for row in c.execute(
            f"SELECT document_id,document_json FROM {old} ORDER BY document_id"
        ).fetchall():
            facts = dict(row["document_json"])
            effects = facts.pop("effects", {}) or {}
            pid = facts["project_id"]
            actor = facts["deleted_by"]
            cause = facts.get("deletion_id") or (
                "legacy-project:" + pid + ":" + facts["deleted_at"]
            )
            objects = [
                {"kind": "project" if key == pid else _kind(key), "resource_id": key}
                for key in dict.fromkeys([pid, *facts.get("resource_ids", [])])
            ]
            complete = effects.get("status") == "complete"
            steps = ["resource:project"]
            payload = {
                "objects": objects,
                "steps": steps,
                "routes": {name: deletions.cleanup_routes()[name].service for name in steps},
                "project": facts,
                "effects": list(effects.get("completed", {}))
                if complete
                else [name for name, _ in _effects()],
            }
            state = (
                "succeeded"
                if complete
                else "queued"
                if effects.get("status") == "pending"
                else "failed"
            )
            inserted = c.execute(
                f"""INSERT INTO {jobs}(kind,task_id,subject,owner_service,actor,payload,progress,
                state,ended_at,created_at,deadline_at,last_error)
                VALUES ('deletion-cleanup.society',%s,%s,'SocietyService',%s,%s,%s,%s,
                CASE WHEN %s='queued' THEN NULL ELSE now() END,%s,now()+interval '7 days',%s)
                ON CONFLICT(kind,task_id) DO NOTHING""",
                (
                    cause,
                    pid,
                    actor,
                    Jsonb(payload),
                    Jsonb(
                        {
                            "effects": effects.get("completed", {}),
                            "completed": steps if complete else [],
                            "historical_attempts": effects.get("attempts", 0),
                            "historical_errors": effects.get("errors", {}),
                        }
                    ),
                    state,
                    state,
                    facts["deleted_at"],
                    "Historical cleanup outcome unconfirmed"
                    if state == "failed"
                    else "",
                ),
            ).rowcount
            if (
                not inserted
                and not c.execute(
                    f"""SELECT 1 FROM {jobs} WHERE kind='deletion-cleanup.society'
                AND task_id=%s AND actor=%s AND payload->'project'=%s""",
                    (cause, actor, Jsonb(facts)),
                ).fetchone()
            ):
                raise ValueError("Conflicting historical Project generation " + cause)
            if active:
                existing = deletions.get(c, "project", pid)
                if existing and existing["cause"] not in (
                    cause,
                    "legacy-deletion:" + pid,
                ):
                    raise ValueError("Conflicting current Project deletion " + pid)
                c.execute(
                    f"""INSERT INTO {deletions.table()} AS d(kind,resource_id,title,project_id,deleted_by,deleted_at,cause)
                    VALUES ('project',%s,%s,%s,%s,%s,%s) ON CONFLICT(kind,resource_id) DO UPDATE SET
                    project_id=excluded.project_id,title=excluded.title,deleted_at=excluded.deleted_at,
                    deleted_by=excluded.deleted_by,cause=excluded.cause""",
                    (pid, pid, pid, actor, facts["deleted_at"], cause),
                )


def _directories(c):
    old = rel("directory_lifecycle", "identity_retirements")
    if not exists(c, old):
        return
    jobs = rel("business_tasks", "tasks")
    markers = deletions.table()
    cleanup_kinds = [
        "deletion-cleanup." + suffix for suffix in deletions.SERVICES.values()
    ]
    # Earlier steps populate the deletion markers in this same transaction.
    # Give the planner their actual cardinality before joining them to all tasks.
    c.execute(f"ANALYZE {markers}")
    c.execute(f"ANALYZE {old}")
    c.execute(f"ANALYZE {jobs}")
    if c.execute(
        f"""SELECT 1 FROM {old} r LEFT JOIN {markers} d ON d.resource_id=r.identity
           AND d.kind IN ('workspace','lineage','resident','project')
           LEFT JOIN {jobs} t ON t.kind=ANY(%s) AND t.task_id=d.cause
           GROUP BY r.identity HAVING count(t.task_id)<>1 LIMIT 1""",
        (cleanup_kinds,),
    ).fetchone():
        raise ValueError("Directory plan has no unique owner cleanup generation")
    c.execute(
        f"""WITH frozen AS (SELECT d.cause,jsonb_object_agg(r.identity,
        jsonb_build_object('root',r.root,'plan',r.plan)) AS objects FROM {old} r JOIN {markers} d
        ON d.resource_id=r.identity AND d.kind IN ('workspace','lineage','resident','project') GROUP BY d.cause)
        UPDATE {jobs} t SET payload=jsonb_set(payload,'{{directories}}',f.objects||coalesce(payload->'directories','{{}}'::jsonb))
        FROM frozen f WHERE t.task_id=f.cause AND t.kind=ANY(%s)""",
        (cleanup_kinds,),
    )
    if c.execute(
        f"""SELECT 1 FROM {old} r JOIN {markers} d ON d.resource_id=r.identity
        AND d.kind IN ('workspace','lineage','resident','project') JOIN {jobs} t ON t.task_id=d.cause AND t.kind=ANY(%s)
        WHERE t.payload->'directories'->r.identity IS DISTINCT FROM jsonb_build_object('root',r.root,'plan',r.plan)
        LIMIT 1""",
        (cleanup_kinds,),
    ).fetchone():
        raise ValueError("Frozen directory paths disagree with the source")
    c.execute(f"DROP TABLE {old}")


def _retired_creations(c):
    old = rel("resource_registry", "retired_creation_records")
    if not exists(c, old):
        return
    jobs = rel("business_tasks", "tasks")
    for row in c.execute(f"SELECT document_id,document_json FROM {old}").fetchall():
        key, doc = row["document_id"], row["document_json"]
        if (
            doc.get("operation_id") != key
            or not doc.get("completed")
            or doc.get("aborted")
            or not doc.get("resource_id")
            or not doc.get("actor")
        ):
            raise ValueError("Unverified retired creation " + key)
        changed = c.execute(
            f"""UPDATE {jobs} SET result_ref=result_ref || %s
                WHERE kind='resource-creation' AND task_id=%s AND subject=%s AND actor=%s AND state='succeeded'
                AND (NOT (result_ref ? 'creation') OR result_ref->'creation'=%s)""",
            (Jsonb({"retired": True, "creation": doc}), key, doc["resource_id"], doc["actor"], Jsonb(doc)),
        )
        if changed.rowcount != 1:
            raise ValueError("Missing or conflicting completed owner task for retired creation " + key)


def _projections(c):
    owner = "resource_registry"
    ledger = deletions.table()
    desc = rel(owner, "discovery_descriptors")
    if exists(c, desc):
        c.execute(f"""INSERT INTO {ledger} AS d(kind,resource_id,title,parent_id,project_id,owner_id,deleted_at,cause)
            SELECT collection,document_id,coalesce(document_json->>'title',''),coalesce(document_json#>>'{{attributes,lineage_id}}',''),
                coalesce(document_json#>>'{{project_ids,0}}',''),coalesce(document_json#>>'{{attributes,personal_owner_id}}',''),
                nullif(document_json->>'deleted_at','')::timestamptz,'legacy-deletion:'||document_id
            FROM {desc} WHERE document_json->>'status'='deleted'
            ON CONFLICT(kind,resource_id) DO UPDATE SET
              title=CASE WHEN d.title='' THEN excluded.title ELSE d.title END,
              owner_id=CASE WHEN d.owner_id='' THEN excluded.owner_id ELSE d.owner_id END,
              parent_id=CASE WHEN d.parent_id='' THEN excluded.parent_id ELSE d.parent_id END,
              project_id=CASE WHEN d.project_id='' THEN excluded.project_id ELSE d.project_id END,
              deleted_at=coalesce(d.deleted_at,excluded.deleted_at)""")
    source = rel(owner, "domain_tombstone_records")
    quarantine = rel(owner, "domain_quarantine_records")
    for t in (source, quarantine):
        if (
            exists(c, t)
            and c.execute(f"""SELECT 1 FROM {t} t WHERE NOT EXISTS (SELECT 1 FROM {ledger} d WHERE
            d.kind=substring(t.document_id from '^([a-z][a-z_0-9]*)_[0-9a-f]{{12}}$') AND d.resource_id=t.document_id) LIMIT 1""").fetchone()
        ):
            raise ValueError("Unmapped historical projection deletion in " + t)
    if exists(c, desc):
        c.execute(f"""DELETE FROM {desc} s USING {ledger} d WHERE s.document_id=d.resource_id AND s.collection=d.kind
            AND s.document_json->>'status'='deleted'""")
    live = rel(owner, "domain_live_records")
    if exists(c, live):
        c.execute(f"""DELETE FROM {live} l USING {ledger} d WHERE l.document_id=d.resource_id
            AND d.kind IN ('resident','lineage','family')""")
    index = rel("resource_release", "resource_index_records")
    if exists(c, index):
        c.execute(f"""DELETE FROM {index} i USING {ledger} d WHERE i.resource_id=d.resource_id
            AND i.record_json->>'resource_type'=d.kind""")


def _historical_cleanup(c):
    jobs = rel("business_tasks", "tasks")
    if not exists(c, jobs):
        return
    markers = deletions.table()
    for row in c.execute(f"""SELECT DISTINCT d.kind FROM {markers} d WHERE d.cause LIKE 'legacy-deletion:%'
        AND NOT EXISTS(SELECT 1 FROM {jobs} j WHERE j.task_id=d.cause AND j.kind IN ('deletion-cleanup.resource','deletion-cleanup.society','deletion-cleanup.execution','deletion-cleanup.web'))""").fetchall():
        kind = row["kind"]
        owner = (
            "SocietyService"
            if kind
            in ("lineage", "resident", "family", "node", "edge", "function_block")
            else "ResourceService"
        )
        c.execute(
            f"""INSERT INTO {jobs}(kind,task_id,actor,subject,owner_service,payload,deadline_at)
            SELECT %s,d.cause,d.deleted_by,d.resource_id,%s,jsonb_build_object('steps',%s::jsonb,'routes',%s::jsonb,'objects',jsonb_build_array(
              jsonb_build_object('kind',d.kind,'resource_id',d.resource_id,'title',d.title,'parent_id',d.parent_id,
              'project_id',d.project_id,'owner_id',d.owner_id))),now()+interval '7 days' FROM {markers} d
            WHERE d.kind=%s AND d.cause LIKE 'legacy-deletion:%%' AND NOT EXISTS (SELECT 1 FROM {jobs} j
              WHERE j.task_id=d.cause AND j.kind IN ('deletion-cleanup.resource','deletion-cleanup.society','deletion-cleanup.execution','deletion-cleanup.web'))""",
            (
                "deletion-cleanup." + deletions.SERVICES[owner],
                owner,
                Jsonb(deletions.steps_for(kind)),
                Jsonb(deletions.routes_for((kind,))),
                kind,
            ),
        )


def _freeze_cleanup_routes(c):
    """Attach destinations to previously queued steps, preserving successful owner checkpoints."""
    jobs = rel("business_tasks", "tasks")
    if not exists(c, jobs):
        return
    declarations = deletions.cleanup_routes()
    rows = c.execute(f"""SELECT kind,task_id,payload FROM {jobs}
        WHERE kind=ANY(%s) AND ended_at IS NULL AND NOT payload ? 'routes' FOR UPDATE""",
        (["deletion-cleanup." + svc for svc in deletions.SERVICES.values()],)).fetchall()
    for row in rows:
        payload = row["payload"]
        steps = set(payload["steps"])
        kinds = {obj["kind"] for obj in payload["objects"]}
        if kinds == {"user"} or kinds == {"search"}:
            steps.update(deletions.routes_for(kinds))
        steps = sorted(steps)
        routes = {step: declarations[step].service for step in steps}
        c.execute(f"""UPDATE {jobs} SET payload=payload||%s::jsonb WHERE kind=%s AND task_id=%s""",
                  (Jsonb({"steps": steps, "routes": routes}), row["kind"], row["task_id"]))
