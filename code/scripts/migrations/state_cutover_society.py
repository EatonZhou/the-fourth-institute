"""Offline Society changes. The caller stops writers and owns the transaction."""
from psycopg import sql
from psycopg.rows import dict_row

from management_common.async_questions import question_answer_id
from management_common.portal.database import _database_schema


def _question_closures(cur):
    cur.execute("""SELECT resident_id,answer_message_id,closed_by,closed_at
                   FROM conversation_question_closures ORDER BY resident_id,closed_at,answer_message_id""")
    closures = {(r["resident_id"], r["answer_message_id"]): r for r in cur.fetchall()}
    cur.execute("""SELECT resident_id,cursor,subject_id FROM conversation_events
                   WHERE event_type='conversation.message.updated' AND payload_json @> '{"question_card_closed":true}'""")
    for event in cur.fetchall():
        rid, subject = event["resident_id"], event["subject_id"]
        key = (rid, question_answer_id(rid, subject))
        row = closures.pop(key, None)
        if row is None:
            raise ValueError("Historical close event has no unique matching answer slot")
        cur.execute("""UPDATE conversation_events SET subject_id=%s,
                       payload_json=payload_json || jsonb_build_object('closed_by',%s::text),
                       occurred_at=%s WHERE resident_id=%s AND cursor=%s""",
                    (key[1], row["closed_by"], row["closed_at"], rid, event["cursor"]))
    for (rid, slot), row in closures.items():
        cur.execute("UPDATE conversation_states SET cursor=cursor+1 WHERE resident_id=%s RETURNING cursor", (rid,))
        head = cur.fetchone()
        if not head:
            raise ValueError("Missing conversation head for closed question")
        cur.execute("""INSERT INTO conversation_events(resident_id,cursor,event_type,subject_id,occurred_at,payload_json)
                       VALUES (%s,%s,'conversation.message.updated',%s,%s,
                               jsonb_build_object('question_card_closed',true,'closed_by',%s::text))""",
                    (rid, head["cursor"], slot, row["closed_at"], row["closed_by"]))
    cur.execute("""SELECT 1 FROM conversation_question_closures q WHERE NOT EXISTS (
                   SELECT 1 FROM conversation_events e WHERE e.resident_id=q.resident_id
                   AND e.subject_id=q.answer_message_id AND e.occurred_at=q.closed_at
                   AND e.event_type='conversation.message.updated' AND e.payload_json @> '{"question_card_closed":true}'
                   AND e.payload_json->>'closed_by'=q.closed_by) LIMIT 1""")
    if cur.fetchone():
        raise ValueError("Unmapped question closure")
    cur.execute("DROP TABLE conversation_question_closures")


# Each select has the destination key, secondary key, position and JSONB value.
_PROGRAM_ROWS = {
    "event_source_progress": ("event_sources", "source_id,''::text,0,checkpoint_json"),
    "component_work": ("component_states", "operator_id,''::text,0,checkpoint_json"),
    "resident_delivery_profiles": ("delivery_profiles", "message_id,''::text,0,checkpoint_json"),
    "pending_event_deliveries": ("event_wires", "wire_id,claim_token,position,delivery_json"),
    "pending_expiry_notices": ("expired_deliveries", "wire_id,cursor,position,notice_json"),
}


def _program_work(cur):
    from management_portal.society_service import program_work_storage
    if not cur.execute("SELECT to_regclass('lineage_program_work') AS t").fetchone()["t"]:
        # Index names are schema-wide. The retired index is recreated on the merged table.
        cur.execute("DROP INDEX IF EXISTS operator_pending_recovery_idx")
        program_work_storage.create_schema(cur)
    for source, (collection, columns) in _PROGRAM_ROWS.items():
        if not cur.execute("SELECT to_regclass(%s) AS t", (source,)).fetchone()["t"]:
            continue
        selection = f"SELECT lineage_id,'{collection}',{columns} FROM {source}"
        cur.execute("INSERT INTO lineage_program_work(lineage_id,collection,key,secondary,position,payload) "
                    + selection + " ON CONFLICT DO NOTHING")
        cur.execute(f"SELECT EXISTS ({selection} EXCEPT SELECT lineage_id,collection,key,secondary,position,payload "
                    "FROM lineage_program_work WHERE collection=%s) AS mismatch", (collection,))
        if cur.fetchone()["mismatch"]:
            raise ValueError(f"Conflicting Program work from {source}")
        cur.execute(f"DROP TABLE {source}")


def _exists(cur, table):
    return cur.execute("SELECT to_regclass(%s) AS t", (table,)).fetchone()["t"] is not None


def _retire_graph_detail(cur, table):
    from management_portal.society_service.lineage.release_snapshot import _view_schema
    release = _view_schema(_database_schema("society"))
    for view in (table, "structure_" + table):
        cur.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(sql.Identifier(release, view)))
    cur.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(table)))
    for event in ("insert", "delete", "update"):
        func = f"snapshot_{table}_{event}"
        cur.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(sql.Identifier(func)))


def _resident_domains(cur):
    from management_portal.society_service.resident import storage
    types = {"instant": "timestamptz", "text": "text", "object": "jsonb", "integer": "bigint", "array": "jsonb"}
    if _exists(cur, "conversation_states"):
        parents = cur.execute("SELECT conname FROM pg_constraint WHERE contype='f' "
                              "AND conrelid='conversation_states'::regclass AND confrelid=to_regclass('residents')").fetchall()
        for row in parents:
            cur.execute(sql.SQL("ALTER TABLE conversation_states DROP CONSTRAINT {}").format(sql.Identifier(row["conname"])))
        cur.execute("ALTER TABLE conversation_states DROP COLUMN IF EXISTS runtime_settings_json")
    if _exists(cur, "residents"):
        cur.execute("DROP TRIGGER IF EXISTS conversation_settings_identity ON residents")
    if _exists(cur, "resident_execution_configuration"):
        cur.execute("DROP TRIGGER IF EXISTS conversation_settings_configuration ON resident_execution_configuration")
        cur.execute("DROP TRIGGER IF EXISTS conversation_settings_registration ON resident_execution_configuration")
    cur.execute("DROP FUNCTION IF EXISTS project_conversation_settings()")
    for source,target,fields in (
        ("resident_execution_configuration","residents",storage.CONFIGURATION_FIELDS),
        ("resident_derivations","residents",storage.PROVENANCE_FIELDS),
        ("resident_observation_cache","resident_sessions",storage.OBSERVATION_FIELDS),
        ("resident_recovery","resident_sessions",storage.RECOVERY_FIELDS),
    ):
        if not _exists(cur, source):
            continue
        columns = [name for name,_ in fields.values()]
        for name, kind in fields.values():
            cur.execute(f"ALTER TABLE {target} ADD COLUMN {name} {types[kind]}")
        live = f"SELECT s.* FROM {source} s JOIN residents r USING(resident_id) WHERE r.deleted_at IS NULL"
        if target == "resident_sessions":
            cur.execute(f"INSERT INTO {target}(resident_id) SELECT resident_id FROM ({live}) src ON CONFLICT DO NOTHING")
        if source == "resident_execution_configuration":
            cur.execute("""UPDATE resident_execution_configuration SET execution_settings_json =
                           execution_settings_json - 'backend_role' - 'backend_role_fallback'
                           WHERE execution_settings_json ?| ARRAY['backend_role','backend_role_fallback']""")
        update = ",".join(f"{name}=s.{name}" for name in columns)
        cur.execute(f"UPDATE {target} d SET {update} FROM ({live}) s WHERE d.resident_id=s.resident_id")
        cur.execute(f"SELECT resident_id,{','.join(columns)} FROM ({live}) s EXCEPT "
                    f"SELECT resident_id,{','.join(columns)} FROM {target}")
        if cur.fetchone():
            raise ValueError(f"Unmapped live Resident data from {source}")
        _retire_graph_detail(cur, source)
    if _exists(cur, "resident_sessions"):
        for index, definition in storage.RECOVERY_INDEXES.items():
            cur.execute(f"CREATE INDEX IF NOT EXISTS {index} {definition}")


def _boards(cur):
    if not _exists(cur, "lineage_blackboards"):
        return
    from management_common.state import reads
    from management_portal.society_service.graph.graph_storage import NODE_TYPES, WIRE_TYPES, RELATION_TYPES
    for table,column,allowed in (("lineage_nodes","node_type",NODE_TYPES),("lineage_edges","edge_type",WIRE_TYPES+RELATION_TYPES)):
        constraint = sql.Identifier(f"{table}_{column}_check")
        rel = sql.Identifier(table)
        cur.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(rel, constraint))
        cur.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK ({} IN ({})) NOT VALID").format(
            rel, constraint, sql.Identifier(column), sql.SQL(",").join(map(sql.Literal, allowed))))
        cur.execute(sql.SQL("ALTER TABLE {} VALIDATE CONSTRAINT {}").format(rel, constraint))
    cur.execute("""INSERT INTO lineage_nodes(node_id,lineage_id,node_type,deleted_at)
                   SELECT board_id,lineage_id,'blackboard',deleted_at FROM lineage_blackboards""")
    cur.execute("""INSERT INTO lineage_components(node_id,title,client_key,created_by_principal_id,config_json)
                   SELECT board_id,title,client_key,created_by_principal_id,config_json FROM lineage_blackboards""")
    cur.execute("""INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id,source_port,
                                            label,client_key,config_json,deleted_at)
                   SELECT wire_id,lineage_id,wire_kind,source_id,board_id,wire_kind,label,client_key,config_json,deleted_at
                   FROM lineage_blackboard_bindings""")
    cur.execute("""SELECT 1 FROM blackboard_heads h LEFT JOIN (
                      SELECT board_id,max(seq)+1 next_seq,count(*) entry_count,sum(size_bytes) total_bytes
                      FROM blackboard_entries GROUP BY board_id) e USING(board_id)
                   WHERE (h.next_seq,h.entry_count,h.total_bytes) IS DISTINCT FROM
                   (coalesce(e.next_seq,1),coalesce(e.entry_count,0),coalesce(e.total_bytes,0)) LIMIT 1""")
    if cur.fetchone():
        raise ValueError("Blackboard counters differ from retained entries")
    cur.execute("""ALTER TABLE blackboard_entries ADD FOREIGN KEY(board_id)
                   REFERENCES lineage_nodes(node_id) ON DELETE CASCADE""")
    for row in cur.execute("SELECT board_id,reader_id,read_seq FROM blackboard_read_positions").fetchall():
        key = "board:" + row["board_id"]
        existing = reads.get_position(cur, row["reader_id"], key) or 0
        reads.set_position(cur, row["reader_id"], key, max(existing, row["read_seq"]))
    cur.execute("DROP TABLE blackboard_heads,blackboard_read_positions")
    for table in ("lineage_blackboard_bindings","lineage_blackboards"):
        _retire_graph_detail(cur, table)


def _family_and_lineage(cur):
    if _exists(cur, "family_maintenance_policy"):
        cur.execute("""ALTER TABLE families ADD COLUMN policy_enabled text[],
                       ADD COLUMN policy_queue_threshold integer, ADD COLUMN policy_review_seconds integer""")
        cur.execute("""UPDATE families f SET policy_enabled=p.enabled,policy_queue_threshold=p.queue_threshold,
                       policy_review_seconds=p.review_seconds FROM family_maintenance_policy p
                       WHERE f.family_id=p.family_id AND f.deleted_at IS NULL""")
        cur.execute("DROP TABLE family_maintenance_policy")
    if _exists(cur, "project_lineage_entries"):
        if cur.execute("""SELECT 1 FROM project_lineage_entries p LEFT JOIN lineages l USING(lineage_id)
                          WHERE p.project_id IS DISTINCT FROM l.project_id LIMIT 1""").fetchone():
            raise ValueError("Project entry does not match its Lineage owner")
        cur.execute("ALTER TABLE lineages ADD COLUMN is_project_entry boolean NOT NULL DEFAULT false")
        cur.execute("""UPDATE lineages l SET is_project_entry=true FROM project_lineage_entries p
                       WHERE p.lineage_id=l.lineage_id AND l.deleted_at IS NULL""")
        cur.execute("CREATE UNIQUE INDEX project_lineage_entry_id ON lineages(project_id) WHERE is_project_entry")
        _retire_graph_detail(cur, "project_lineage_entries")
    if _exists(cur, "portal_human_notifications"):
        pk = cur.execute("SELECT conname FROM pg_constraint WHERE conrelid='lineage_human_notifications'::regclass "
                         "AND contype='p'").fetchone()["conname"]
        cur.execute(sql.SQL("ALTER TABLE lineage_human_notifications DROP CONSTRAINT {}, ALTER COLUMN lineage_id "
                            "DROP NOT NULL, ADD CHECK(lineage_id IS NULL OR lineage_id<>'')").format(sql.Identifier(pk)))
        cur.execute("CREATE UNIQUE INDEX human_notification_scope ON lineage_human_notifications((coalesce(lineage_id,'')))")
        cur.execute("INSERT INTO lineage_human_notifications(lineage_id,notifications_json) "
                    "SELECT NULL,notifications_json FROM portal_human_notifications")
        cur.execute("DROP TABLE portal_human_notifications")


def _graph(cur):
    if _exists(cur, "lineage_decision_nodes"):
        cur.execute("""ALTER TABLE lineage_nodes ADD COLUMN control jsonb CHECK(control IS NULL OR (
                       control ? 'control_kind' AND control->>'control_kind' IN ('filter','selector','reducer','loop')))""")
        cur.execute("""UPDATE lineage_nodes n SET control=jsonb_build_object(
                       'control_kind',d.control_kind,'control_settings',d.control_settings_json)
                       FROM lineage_decision_nodes d WHERE d.node_id=n.node_id""")
        if cur.rowcount != cur.execute("SELECT count(*) n FROM lineage_decision_nodes").fetchone()["n"]:
            raise ValueError("Unmapped decision control")
        _retire_graph_detail(cur, "lineage_decision_nodes")
    if _exists(cur, "lineage_observation_targets"):
        cur.execute("""ALTER TABLE lineage_edges ADD COLUMN target_edge_id text REFERENCES lineage_edges(edge_id) ON DELETE CASCADE
                       DEFERRABLE INITIALLY DEFERRED""")
        cur.execute("""UPDATE lineage_edges e SET target_edge_id=o.target_edge_id FROM lineage_observation_targets o
                       WHERE e.edge_id=o.edge_id""")
        if cur.rowcount != cur.execute("SELECT count(*) n FROM lineage_observation_targets").fetchone()["n"]:
            raise ValueError("Unmapped observation target")
        cur.execute("SET CONSTRAINTS lineage_edges_target_edge_id_fkey IMMEDIATE")
        cur.execute("SET CONSTRAINTS lineage_edges_target_edge_id_fkey DEFERRED")
        _retire_graph_detail(cur, "lineage_observation_targets")
    if _exists(cur, "lineage_resident_nodes"):
        _retire_graph_detail(cur, "lineage_resident_nodes")
    if _exists(cur, "context_absorption_work"):
        from management_portal.society_service.relation_work_storage import RECOVERY_INDEXES
        cur.execute("ALTER TABLE workspace_handoff_work ADD COLUMN kind text NOT NULL DEFAULT 'handoff' "
                    "CHECK(kind IN ('handoff','absorption'))")
        pk = cur.execute("SELECT conname FROM pg_constraint WHERE conrelid='workspace_handoff_work'::regclass "
                         "AND contype='p'").fetchone()["conname"]
        cur.execute(sql.SQL("ALTER TABLE workspace_handoff_work DROP CONSTRAINT {}, ADD PRIMARY KEY(lineage_id,edge_id,kind), "
                            "ALTER COLUMN kind DROP DEFAULT").format(sql.Identifier(pk)))
        cur.execute("INSERT INTO workspace_handoff_work(lineage_id,edge_id,progress_json,kind) "
                    "SELECT lineage_id,edge_id,progress_json,'absorption' FROM context_absorption_work")
        cur.execute("SELECT lineage_id,edge_id,progress_json FROM context_absorption_work EXCEPT "
                    "SELECT lineage_id,edge_id,progress_json FROM workspace_handoff_work WHERE kind='absorption'")
        if cur.fetchone():
            raise ValueError("Unmapped absorption work")
        _retire_graph_detail(cur, "context_absorption_work")
        for name, ddl in RECOVERY_INDEXES.items():
            cur.execute(f"CREATE INDEX {name} {ddl}")


_SNAPSHOT_COLUMNS = {
    "source_cursor": "bigint", "source_fingerprint": "text", "message_fingerprint": "text",
    "message_ids_json": "jsonb", "generation": "bigint", "incremental_generations": "bigint",
    "model_version": "text", "account_id": "text", "prompt_version": "text",
    "stale": "boolean", "last_error": "text", "rebuilt_at": "timestamptz", "snapshot_updated_at": "timestamptz",
}


def _context(cur):
    for source, target, columns in (
        ("snapshots", "residents", _SNAPSHOT_COLUMNS),
        ("work_summary_layers", "work_summaries", {"layers": "jsonb", "maintenance": "jsonb"}),
    ):
        if not cur.execute("SELECT to_regclass(%s) AS t", (source,)).fetchone()["t"]:
            continue
        for name, datatype in columns.items():
            cur.execute(f"ALTER TABLE {target} ADD COLUMN IF NOT EXISTS {name} {datatype}")
        mapping = {name: "updated_at" if name == "snapshot_updated_at" else name for name in columns}
        equal = " AND ".join(f"d.{dst} IS NOT DISTINCT FROM s.{src}" for dst, src in mapping.items())
        assignments = ",".join(f"{dst}=s.{src}" for dst, src in mapping.items())
        cur.execute(f"UPDATE {target} d SET {assignments} FROM {source} s "
                    f"WHERE d.resident_id=s.resident_id AND NOT ({equal})")
        cur.execute(f"SELECT 1 FROM {source} s WHERE NOT EXISTS (SELECT 1 FROM {target} d "
                    f"WHERE d.resident_id=s.resident_id AND {equal}) LIMIT 1")
        if cur.fetchone():
            raise ValueError(f"Unmapped {source} row")
        cur.execute(f"DROP TABLE {source}")
    cur.execute("DROP TABLE IF EXISTS resident_embeddings, routing_eval_cases, routing_eval_submissions")


def _scope(cur, schema="society"):
    cur.execute("SELECT current_setting('search_path') AS path")
    old = cur.fetchone()["path"]
    cur.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(_database_schema(schema))))
    return old


_CASCADE = {
    "lineage_nodes": ("lineage_components", "lineage_edges", "lineage_node_references", "function_blocks"),
    "lineage_edges": ("lineage_edges", "lineage_handoff_items", "lineage_handoff_invocations"),
    "function_blocks": ("function_block_elements",),
    "residents": ("resident_workspace_bindings", "family_residents", "resident_execution_work", "application_targets"),
    "lineages": ("lineage_nodes", "lineage_edges", "lineage_node_references", "function_blocks",
                 "lineage_layout_positions", "families", "lineage_program_work", "effect_work",
                 "lineage_move_operations", "resident_creation_operations", "resident_mailbox_progress",
                 "lineage_shared_state", "lineage_human_notifications", "lineage_resource_projection",
                 "workspace_handoff_work", "application_targets", "wire_delivery_budgets", "wire_delivery_receipts"),
}


def _owned_foreign_keys(cur):
    for parent, children in _CASCADE.items():
        rows = cur.execute("""
            SELECT c.conname,child.relname,pg_get_constraintdef(c.oid) AS ddl
            FROM pg_constraint c JOIN pg_class child ON child.oid=c.conrelid
            WHERE child.relnamespace=current_schema()::regnamespace AND child.relname=ANY(%s)
              AND c.contype='f' AND c.confrelid=to_regclass(%s) AND c.confdeltype='a'
            ORDER BY child.relname,c.conname""", (list(children),parent)).fetchall()
        for row in rows:
            # pg_get_constraintdef omits default NO ACTION. Keep all existing
            # FK columns, match criteria and deferral properties.
            relation = sql.Identifier(row["relname"])
            name = sql.Identifier(row["conname"])
            ddl, separator, tail = row["ddl"].partition(" DEFERRABLE")
            cur.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}, ADD CONSTRAINT {} ").format(relation, name, name)
                        + sql.SQL(ddl + " ON DELETE CASCADE" + separator + tail))
    # Conversation history has an independent lifetime. Keep its own head-to-event
    # FKs while removing any deployed name for the head-to-Resident constraint.
    for row in cur.execute("""SELECT conname FROM pg_constraint WHERE contype='f'
            AND conrelid=to_regclass('conversation_states') AND confrelid=to_regclass('residents')""").fetchall():
        cur.execute(sql.SQL("ALTER TABLE conversation_states DROP CONSTRAINT {}").format(sql.Identifier(row["conname"])))
    if _exists(cur, "lineage_deletion_operations"):
        cur.execute("ALTER TABLE lineage_deletion_operations DROP CONSTRAINT IF EXISTS lineage_deletion_operations_lineage_id_fkey")


def _resident_lifecycle_tasks(cur):
    """Preserve pending action and step IDs, including completed transfer observations."""
    from psycopg.types.json import Jsonb
    from management_portal.society_service.resident.lifecycle import KINDS, task_kind
    jobs = sql.Identifier(_database_schema("business_tasks"), "tasks").as_string()

    operations = _exists(cur, "resident_lifecycle_operations")
    transfers = _exists(cur, "resident_workspace_transfers")
    if not operations and not transfers:
        return
    rows = cur.execute("SELECT * FROM resident_lifecycle_operations ORDER BY operation_id").fetchall() if operations else []
    history = {r["operation_id"]: r for r in cur.execute(
        "SELECT * FROM resident_workspace_transfers").fetchall()} if transfers else {}
    seen = {row["operation_id"] for row in rows}
    rows.extend({"operation_id":key, "resident_id":item["resident_id"], "payload_json":{"steps":[], "next_step":0},
                 "available_at":None,"last_error":""} for key,item in history.items() if key not in seen)
    for row in rows:
        key, rid = row["operation_id"], row["resident_id"]
        payload = {"resident_id":rid, "stream":"lifecycle:"+rid}
        progress = dict(row["payload_json"])
        if not isinstance(progress["steps"], list) or not 0 <= progress["next_step"] <= len(progress["steps"]):
            raise ValueError("Invalid historical Resident lifecycle cursor: " + key)
        kind = task_kind(progress["steps"])
        state = "failed" if progress.pop("status", None) == "failed" else ("queued" if key in seen else "succeeded")
        if transfer := history.get(key):
            if transfer["resident_id"] != rid:
                raise ValueError("Conflicting transfer owner: " + key)
            kind = KINDS["directory_dependencies"]
            payload["transfer"] = {field: transfer[field] for field in ("instruction_id","source_lineage_id","target_lineage_id")}
        cur.execute(f"""INSERT INTO {jobs}(kind,task_id,owner_service,subject,order_key,state,progress,payload,
                          deadline_at,next_attempt_at,last_error,ended_at)
                      VALUES(%s,%s,'SocietyService',%s,%s,%s,%s,%s,transaction_timestamp()+interval '7 days',
                             coalesce(%s,transaction_timestamp()),%s,
                             CASE WHEN %s THEN transaction_timestamp() END)""",
                    (kind,key,rid,payload["stream"],state,Jsonb(progress),Jsonb(payload),row["available_at"],
                     row["last_error"],state != "queued"))
        target = cur.execute(f"SELECT subject,payload,progress,state FROM {jobs} WHERE kind=%s AND task_id=%s",
                             (kind,key)).fetchone()
        if target != {"subject":rid, "payload":payload, "progress":progress, "state":state}:
            raise ValueError("Resident lifecycle conversion mismatch: " + key)
    cur.execute("DROP TABLE IF EXISTS resident_workspace_transfers, resident_lifecycle_operations")


def _historical_deletions(cur):
    """Collect deletion facts before removing membership, endpoints or metadata.

    The maintenance window excludes new graph writers. Watch edges can watch
    another edge, so inherit retirement transitively, including across Lineages.
    """
    ledger = sql.Identifier(_database_schema("resource_registry"), "deleted_identities")
    cur.execute("""CREATE TEMP TABLE society_retirement_set (
        kind text, resource_id text, title text, parent_id text, project_id text,
        owner_id text, deleted_at timestamptz NOT NULL, deleted_by text,
        PRIMARY KEY(kind,resource_id)) ON COMMIT DROP""")
    cur.execute("""INSERT INTO pg_temp.society_retirement_set
        SELECT 'lineage',lineage_id,title,project_id,project_id,'',deleted_at,deleted_by
        FROM lineages WHERE deleted_at IS NOT NULL""")
    cur.execute("""INSERT INTO pg_temp.society_retirement_set
        SELECT 'resident',r.resident_id,r.title,n.lineage_id,coalesce(nullif(r.historical_project_id,''),l.project_id),
               r.personal_owner_id,coalesce(r.deleted_at,l.deleted_at),coalesce(r.deleted_by,l.deleted_by)
        FROM residents r LEFT JOIN lineage_nodes n ON n.node_id=r.resident_id
        LEFT JOIN lineages l USING(lineage_id)
        WHERE coalesce(r.deleted_at,l.deleted_at) IS NOT NULL""")
    cur.execute("""INSERT INTO pg_temp.society_retirement_set
        SELECT 'family',f.resource_id,f.title,f.lineage_id,l.project_id,'',
               coalesce(f.deleted_at,l.deleted_at),l.deleted_by
        FROM families f JOIN lineages l USING(lineage_id)
        WHERE coalesce(f.deleted_at,l.deleted_at) IS NOT NULL""")
    cur.execute("""INSERT INTO pg_temp.society_retirement_set
        SELECT CASE WHEN n.node_type='function_block' OR starts_with(n.node_id,'fbi_') THEN 'function_block'
                    WHEN n.node_type='blackboard' THEN 'blackboard' ELSE 'node' END,
               n.node_id,coalesce(b.title,c.title),n.lineage_id,l.project_id,'',
               coalesce(n.deleted_at,l.deleted_at),l.deleted_by
        FROM lineage_nodes n JOIN lineages l USING(lineage_id)
        LEFT JOIN function_blocks b ON b.function_block_id=n.node_id
        LEFT JOIN lineage_components c USING(node_id)
        WHERE n.node_type IS DISTINCT FROM 'resident' AND coalesce(n.deleted_at,l.deleted_at) IS NOT NULL""")
    cur.execute("""WITH RECURSIVE direct AS (
        SELECT e.edge_id, coalesce(e.deleted_at,l.deleted_at,s.deleted_at,t.deleted_at) AS retired
        FROM lineage_edges e JOIN lineages l USING(lineage_id)
        LEFT JOIN pg_temp.society_retirement_set s ON s.resource_id=e.source_node_id
        LEFT JOIN pg_temp.society_retirement_set t ON t.resource_id=e.target_node_id
        WHERE coalesce(e.deleted_at,l.deleted_at,s.deleted_at,t.deleted_at) IS NOT NULL
    ), affected(edge_id,retired) AS (
        SELECT edge_id,retired FROM direct UNION
        SELECT e.edge_id,a.retired FROM affected a JOIN lineage_edges e ON e.target_edge_id=a.edge_id
    )
    INSERT INTO pg_temp.society_retirement_set
        SELECT 'edge',e.edge_id,e.label,e.lineage_id,l.project_id,'',coalesce(e.deleted_at,a.retired),l.deleted_by
        FROM (SELECT edge_id,min(retired) AS retired FROM affected GROUP BY edge_id) a
        JOIN lineage_edges e USING(edge_id) JOIN lineages l USING(lineage_id)""")
    # Use owner facts to supply missing registry metadata, retaining an existing
    # cause (and any cleanup already linked to it). Preserve unknown timestamps.
    cur.execute(sql.SQL("""INSERT INTO {} AS d
        (kind,resource_id,title,parent_id,project_id,owner_id,deleted_at,deleted_by,cause)
        SELECT kind,resource_id,coalesce(title,''),coalesce(parent_id,''),coalesce(project_id,''),
               coalesce(owner_id,''),deleted_at,coalesce(deleted_by,''),
               'legacy-deletion:'||resource_id FROM pg_temp.society_retirement_set
        ON CONFLICT(kind,resource_id) DO UPDATE SET
            title=coalesce(nullif(d.title,''),excluded.title),
            parent_id=coalesce(nullif(d.parent_id,''),excluded.parent_id),
            project_id=coalesce(nullif(d.project_id,''),excluded.project_id),
            owner_id=coalesce(nullif(d.owner_id,''),excluded.owner_id),
            deleted_by=coalesce(nullif(d.deleted_by,''),excluded.deleted_by),
            deleted_at=coalesce(d.deleted_at,excluded.deleted_at)
        WHERE d.deleted_at IS NULL OR (d.title='' AND excluded.title<>'')
           OR (d.parent_id='' AND excluded.parent_id<>'') OR (d.project_id='' AND excluded.project_id<>'')
           OR (d.owner_id='' AND excluded.owner_id<>'') OR (d.deleted_by='' AND excluded.deleted_by<>'')
        """).format(ledger))
    missing = cur.execute(sql.SQL("""SELECT s.kind,s.resource_id FROM pg_temp.society_retirement_set s
        LEFT JOIN {} d USING(kind,resource_id) WHERE d.cause IS NULL OR d.deleted_at IS NULL LIMIT 1""")
        .format(ledger)).fetchone()
    if missing:
        raise ValueError(f"Missing historical deletion identity: {missing}")
    _remove_historical_owners(cur)
    cur.execute("DROP TABLE pg_temp.society_retirement_set")


def _remove_historical_owners(cur):
    # Members, history, and cross-Lineage references do not share a lifetime.
    # Never delete a graph before the complete fixed point has been recorded.
    history = ("conversation_states", "conversation_events", "conversation_input_states", "trigger_paths")
    def history_counts():
        return {table: cur.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] for table in history}
    expected = history_counts()
    cur.execute("CREATE INDEX ON pg_temp.society_retirement_set(resource_id)")
    cur.execute("ANALYZE pg_temp.society_retirement_set")
    affected = "pg_temp.society_retirement_set"
    if cur.execute(f"""SELECT 1 FROM lineage_nodes n JOIN {affected} l
            ON l.kind='lineage' AND l.resource_id=n.lineage_id
            WHERE NOT EXISTS(SELECT FROM {affected} d WHERE d.resource_id=n.node_id) LIMIT 1""").fetchone():
        raise ValueError("Deleted Lineage contains an unmapped graph identity")
    # Refuse to retire a graph whose queued delivery still requires a decision.
    if cur.execute(f"""SELECT 1 FROM lineage_program_work w JOIN {affected} d
            ON w.lineage_id=d.parent_id AND w.key=d.resource_id
            WHERE w.collection='event_wires' AND d.kind='edge' LIMIT 1""").fetchone():
        raise ValueError("Historical wire still owns a queued delivery; settle it before deleting the graph")
    cur.execute(f"DELETE FROM function_block_elements e USING {affected} d WHERE e.element_id=d.resource_id")
    cur.execute(f"DELETE FROM lineage_layout_positions p USING {affected} d WHERE p.object_id=d.resource_id")
    cur.execute(f"DELETE FROM workspace_handoff_work w USING {affected} d WHERE w.edge_id=d.resource_id AND d.kind='edge'")
    for table in ("wire_delivery_receipts", "wire_delivery_budgets"):
        cur.execute(f"DELETE FROM {table} w USING {affected} d WHERE w.lineage_id=d.parent_id "
                    "AND w.wire_id=d.resource_id AND d.kind='edge'")
    cur.execute(f"""DELETE FROM lineage_program_work w USING {affected} d WHERE w.lineage_id=d.parent_id
        AND w.key=d.resource_id AND w.collection IN ('event_sources','component_states','expired_deliveries')""")
    cur.execute(f"""DELETE FROM family_relay_entries e USING {affected} r WHERE r.kind='resident'
        AND e.section='links' AND e.value->>'resident_id'=r.resource_id""")
    from management_common.state import reads
    for row in cur.execute(f"SELECT resource_id FROM {affected} WHERE kind='blackboard'").fetchall():
        reads.forget_conversation(cur, "board:" + row["resource_id"])
    cur.execute(f"DELETE FROM lineage_edges e USING {affected} d WHERE d.kind='edge' AND d.resource_id=e.edge_id")
    cur.execute(f"""DELETE FROM lineage_nodes n USING {affected} d WHERE d.kind IN
        ('resident','node','blackboard','function_block') AND n.node_id=d.resource_id""")
    cur.execute(f"DELETE FROM families f USING {affected} d WHERE d.kind='family' AND d.resource_id=f.resource_id")
    cur.execute(f"DELETE FROM residents r USING {affected} d WHERE d.kind='resident' AND r.resident_id=d.resource_id")
    cur.execute(f"DELETE FROM lineages l USING {affected} d WHERE d.kind='lineage' AND l.lineage_id=d.resource_id")
    if history_counts() != expected:
        raise ValueError("Historical conversation or trigger path changed while removing retired owners")


def _has_soft_owners(cur):
    return cur.execute("""SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('lineage_nodes')
                       AND attname='deleted_at' AND NOT attisdropped""").fetchone() is not None


def _remove_soft_columns(cur):
    # This phase follows the ledger write, deletion of retired rows and replacement
    # of workspace guards. Only the explicitly owned export views depend on these columns.
    from management_portal.society_service.lineage import release_snapshot
    name = _database_schema("society")
    export = release_snapshot._view_schema(name)
    for view in ("lineages", "structure_lineages", "lineage_nodes", "lineage_edges",
                 "residents", "structure_residents", "families"):
        cur.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(sql.Identifier(export, view)))
    # Settle only deferred keys involving these owner tables before ALTER TABLE.
    affected = ["lineages","lineage_nodes","lineage_edges","residents","families"]
    constraints = cur.execute("""SELECT DISTINCT n.nspname,k.conname,k.condeferred FROM pg_constraint k
        JOIN pg_namespace n ON n.oid=k.connamespace WHERE k.condeferrable
        AND (k.conrelid=ANY(%s::regclass[]) OR k.confrelid=ANY(%s::regclass[]))""",
        (affected,affected)).fetchall()
    for row in constraints:
        cur.execute(sql.SQL("SET CONSTRAINTS {} IMMEDIATE").format(sql.Identifier(row["nspname"],row["conname"])))
    for table, columns in {"residents":("historical_project_id","deleted_by","deleted_at"),
                           "lineages":("deleted_by","deleted_at"),"lineage_nodes":("deleted_at",),
                           "lineage_edges":("deleted_at",),"families":("deleted_at",)}.items():
        for column in columns:
            cur.execute(sql.SQL("ALTER TABLE {} DROP COLUMN {}").format(sql.Identifier(table),sql.Identifier(column)))
    cur.execute("ALTER TABLE lineage_nodes ALTER COLUMN node_type SET NOT NULL")
    cur.execute("""ALTER TABLE lineage_edges ADD CONSTRAINT lineage_edges_endpoints_check
                   CHECK(edge_type IS NOT NULL AND source_node_id IS NOT NULL
                         AND (target_node_id IS NOT NULL OR edge_type='watch'))""")
    cur.execute("""ALTER TABLE residents ADD CONSTRAINT residents_live_workspace CHECK(owned_workspace_id IS NOT NULL)""")
    cur.execute("CREATE INDEX families_lineage_idx ON families(lineage_id)")
    cur.execute("CREATE UNIQUE INDEX family_lineage_scope ON families(lineage_id) WHERE lineage_scope")
    cur.execute("CREATE INDEX lineage_nodes_lineage_idx ON lineage_nodes(lineage_id,node_type,node_id)")
    cur.execute("CREATE INDEX lineage_edges_lineage_idx ON lineage_edges(lineage_id,edge_type,edge_id)")
    cur.execute("CREATE INDEX lineage_event_sources_idx ON lineage_nodes(lineage_id,node_id) WHERE node_type='event_source'")
    release_snapshot.install(cur.connection, name)
    for row in constraints:
        if row["condeferred"]:
            cur.execute(sql.SQL("SET CONSTRAINTS {} DEFERRED").format(sql.Identifier(row["nspname"],row["conname"])))


def _workspace_fences(cur):
    from management_portal.society_service import workspace_dependencies as guards

    if not _exists(cur, "resident_workspace_bindings"):
        return
    schema = _database_schema("society")
    workspace = sql.Identifier(_database_schema("workspace"), "workspaces")
    # A shared Workspace database can have triggers for more than one
    # Society schema. Only drop triggers attached to this owner's function.
    rows = cur.execute("""SELECT t.tgname FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
                          WHERE t.tgrelid=to_regclass(%s) AND NOT t.tgisinternal
                          AND p.pronamespace=current_schema()::regnamespace AND p.proname='workspace_deleted_bindings'""",
                       (workspace.as_string(),)).fetchall()
    for row in rows:
        cur.execute(sql.SQL("DROP TRIGGER {} ON {}").format(sql.Identifier(row["tgname"]), workspace))
    cur.execute("DROP FUNCTION IF EXISTS workspace_deleted_bindings()")
    for table, fk in (("residents", "residents_owned_workspace_fk"),
                      ("resident_workspace_bindings", "resident_workspace_target_fk")):
        cur.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT IF EXISTS {}").format(sql.Identifier(table),sql.Identifier(fk)))
        cur.execute(sql.SQL("DROP TRIGGER IF EXISTS workspace_binding_active_v2 ON {}").format(sql.Identifier(table)))
    cur.execute("DROP FUNCTION IF EXISTS workspace_binding_active_v2()")
    guards.install_workspace_binding_fence(cur)
    guards.install_workspace_move_fence(cur)
    if not guards._binding_fence_installed(cur, schema):
        raise ValueError("Workspace binding guards missing after conversion")


_HISTORICAL_FORK_KEYS = (
    'create_resident_context_fork:39d9e517e3b58a964df7fc24356adaa484bae21c735842d7da3f635ae9368a0e',
    'create_resident_context_fork:eb1f4e6d34f650f2dd5b335044eef8b50b99d0de7148ca07372e2b1c688496b8',
    'create_resident_fork_from_message:2a7b002feaa4b1fdbc77f023890c7ac45916123a5cf26b0a29d5ca99d58a7e7f',
    'create_resident_fork_from_message:45709cf685d3a8f1d57e788c04708ee00c8294347a36a45e5fb0d266f9e4f6b8',
    'create_resident_fork_from_message:5b3cef466311c62881ff3bb5db9c09fc762d95be4bc95c6f9b89e9013e7ac859',
    'create_resident_full_context_fork:696e3bc2eef373cbbcb16a9d5f74adde69587ec7fad399fa846647a3e5034373',
    'create_resident_full_context_fork:7ba74fc93ba6aa2e3e588456be943603a3c00541d0575a87dff4a3c055b7d5da',
    'create_resident_full_context_fork:8b56f15623452ced1f2d5e34de7d8b7a54dfc8fb0a6cf84342b653c240e207da',
    'create_resident_full_context_fork:8cd54dede1203a94399c691a1af84228383f5feca08735f48f812421c7ddbc4e',
    'create_resident_full_context_fork:e183d640ee2c050f3de34d5ef381f574c2f737e5c08cfc7eb866b9a4e9a4f4c4',
    'create_resident_full_context_fork:ea02824a7a804993f6d2792e323d88436fe14a46f028f76b9b6fb952d01bded3',
    'create_resident_full_context_fork:f4c7f0daccf06a0807493340ca3ef6ac27612a07f93768614279a450b454cfce',
)
_ABORT_OPERATION = "resident:9219db1ac8c22610e32216bbc7bf67303252f7cea4f9e87a488ee82c053fcb1e"


def _creation_backlog(cur):
    """Settle only proven unowned historical attempts during the stopped-service phase."""
    import json
    from management_portal.resources.creation import creation_operation_key

    intents = sql.Identifier(_database_schema("directory_lifecycle"),"society_creation_intents")
    creations = sql.Identifier(_database_schema("directory_lifecycle"),"resource_creations")
    tasks = sql.Identifier(_database_schema("business_tasks"),"tasks")
    if not _exists(cur,intents.as_string()):
        return
    if _exists(cur, "resident_lifecycle_operations"):
        abort = cur.execute(sql.SQL("""SELECT i.request,i.snapshot,r.actor,r.operation_id,r.payload,r.aborted,
                       r.cleanup_complete FROM resident_lifecycle_operations op JOIN {} i ON i.operation_id=op.operation_id
                       LEFT JOIN {} r ON r.resource_id=op.resident_id
                       WHERE op.operation_id=%s AND op.resident_id='resident_cdfa8a8d46f2'
                         AND op.payload_json->'steps'->0->>'creation_instruction_id'='inst_lin_a01a454323b6ab8ab7f8'
                         AND op.payload_json->'steps'->0->>'creation_operation_id'=op.operation_id
                         AND op.payload_json->'steps'->0->>'kind'='registration_abort'
                         AND (op.payload_json->>'next_step')::int=0 AND jsonb_array_length(op.payload_json->'steps')=1
                         AND NOT EXISTS (SELECT 1 FROM residents WHERE resident_id=op.resident_id)
                         AND NOT (i.snapshot ?| ARRAY['completed','cancellation','cancellation_requested'])
                       FOR UPDATE OF i,op""").format(intents,creations),(_ABORT_OPERATION,)).fetchone()
        if abort:
            if (abort["aborted"] and abort["cleanup_complete"] and abort["payload"] == abort["request"]
                    and abort["actor"] == abort["snapshot"]["record"]["created_by"]
                    and creation_operation_key(abort["actor"],_ABORT_OPERATION) == abort["operation_id"]):
                # Finish provider release through the original compensation owner.
                cur.execute(sql.SQL("""UPDATE {} SET snapshot=jsonb_set(snapshot,'{{cancellation}}',
                    jsonb_build_object('actor',%s::text,'at',transaction_timestamp())) WHERE operation_id=%s""")
                    .format(intents),(abort["actor"],_ABORT_OPERATION))
            else:
                cur.execute("""UPDATE resident_lifecycle_operations SET
                    payload_json=jsonb_set(payload_json,'{status}','"failed"'::jsonb),
                    last_error='Registration has no durable owner outcome; manual review required'
                    WHERE operation_id=%s""", (_ABORT_OPERATION,))
    for key in _HISTORICAL_FORK_KEYS:
        row = cur.execute(sql.SQL("""SELECT i.snapshot,j.subject,j.actor,r.operation_id,r.actor AS creator,
                         r.completed,r.aborted,r.cleanup_complete, s.resident_id AS registered
                     FROM {} j JOIN {} i ON i.operation_id=j.task_id
                     LEFT JOIN {} r ON r.resource_id=i.snapshot->>'resident_id'
                     LEFT JOIN residents s ON s.resident_id=i.snapshot->>'resident_id'
                     WHERE j.kind='resource-fork-creation' AND i.operation_id=%s AND j.state='queued'
                       AND j.lease_owner IS NULL AND j.cancel_requested_at IS NULL
                     FOR UPDATE OF j,i""").format(tasks,intents,creations),(key,)).fetchone()
        if not row or row["registered"] or not row["snapshot"].get("resident_id"):
            continue
        if row["subject"] not in ("",row["snapshot"]["resident_id"]) or row["snapshot"].get("completed"):
            raise ValueError(f"Inconsistent historical Fork identity: {key}")
        if not row["operation_id"]:
            reason = "Fork has neither a directory creation journal nor a registered Resident"
        elif (row["aborted"] and row["cleanup_complete"] and not row["completed"]
              and creation_operation_key(row["creator"],key) == row["operation_id"]):
            reason = "Fork directory creation was aborted and cleanup completed"
        else:
            continue
        cur.execute(sql.SQL("UPDATE {} SET state='failed',ended_at=transaction_timestamp(), "
                            "updated_at=transaction_timestamp(),last_error=%s WHERE kind='resource-fork-creation' AND task_id=%s")
                    .format(tasks),(reason,key))
        cur.execute(sql.SQL("UPDATE {} SET snapshot=snapshot || %s::jsonb WHERE operation_id=%s")
                    .format(intents),(json.dumps({"expiry_review":reason}),key))


# Explicit 2026-12-05 snapshot cohort. A newer occurrence must never be expired by age.
_FACADE_COHORT = (
    ('resident_abb9a21130c8', 'msg_1c79746991493ab56c4c67555027e134', 'huanyu', '2026-11-05 11:07:16.667000+08:00'),
    ('resident_d0c8bd09a396', 'msg_1ac1aa54066db0ad6ec702199045a32b', 'resident_dfc7781a9baa', '2026-11-28 00:27:16.990000+08:00'),
    ('resident_dc1768786b22', 'msg_154d7c9c8abcf55d085d9d2e79a34298', 'resident_4479b8264cb0', '2026-10-30 19:31:08.083000+08:00'),
    ('resident_dc1768786b22', 'msg_1daab780a8925613bea5148beaa7a4ad', 'resident_4479b8264cb0', '2026-10-30 19:48:15.673000+08:00'),
    ('resident_dc1768786b22', 'msg_21b7165a5572b9e4d15f399cfa8feb76', 'resident_4479b8264cb0', '2026-10-30 15:47:31.193000+08:00'),
    ('resident_dc1768786b22', 'msg_24cc9b22dafa6bb3dcafaa3b30554165', 'resident_4479b8264cb0', '2026-10-30 16:59:17.222000+08:00'),
    ('resident_dc1768786b22', 'msg_31d06f7b9417b07b75ddcde1a1de1c4e', 'resident_4479b8264cb0', '2026-10-30 15:27:27.789000+08:00'),
    ('resident_dc1768786b22', 'msg_466d0c07d945471a1326b0ade78e3efc', 'resident_4479b8264cb0', '2026-10-30 17:01:56.370000+08:00'),
    ('resident_dc1768786b22', 'msg_5069c92e11f34c7c40587f29aef48416', 'resident_4479b8264cb0', '2026-10-30 19:13:22.285000+08:00'),
    ('resident_dc1768786b22', 'msg_51440b9b03a158e6cdfde567e69df950', 'resident_4479b8264cb0', '2026-10-30 19:25:36.483000+08:00'),
    ('resident_dc1768786b22', 'msg_52a10c93ee72a27b11cd0d05c734f1f7', 'resident_4479b8264cb0', '2026-10-30 16:10:03.643000+08:00'),
    ('resident_dc1768786b22', 'msg_60833b755be0206ea9b426f3fe33d595', 'resident_4479b8264cb0', '2026-10-30 16:46:31.493000+08:00'),
    ('resident_dc1768786b22', 'msg_6b054bde894fd9c1d9559bac32164f6a', 'resident_4479b8264cb0', '2026-10-30 18:41:29.105000+08:00'),
    ('resident_dc1768786b22', 'msg_781343b3626086c423b16ef8ce6951e6', 'resident_4479b8264cb0', '2026-10-30 16:22:37.420000+08:00'),
    ('resident_dc1768786b22', 'msg_7dd0e6345d3c4465ccd078a1c4a56a7c', 'resident_4479b8264cb0', '2026-10-30 18:30:53.343000+08:00'),
    ('resident_dc1768786b22', 'msg_84cccd368fb521baceff19868bb3948a', 'resident_4479b8264cb0', '2026-10-30 18:21:22.852000+08:00'),
    ('resident_dc1768786b22', 'msg_89512f1fbb188a846c3cbc4b021e7353', 'resident_4479b8264cb0', '2026-10-30 18:50:01.735000+08:00'),
    ('resident_dc1768786b22', 'msg_94dc1ebba6cddaf679a8048f0aced3dd', 'resident_4479b8264cb0', '2026-10-30 19:02:05.008000+08:00'),
    ('resident_dc1768786b22', 'msg_9f54ceb6aef6da7c96f5a180e858318d', 'resident_4479b8264cb0', '2026-10-30 18:07:14.947000+08:00'),
    ('resident_dc1768786b22', 'msg_b81f803bc5a5ab62ca920b4e0d33bb3b', 'resident_4479b8264cb0', '2026-10-30 19:38:34.135000+08:00'),
    ('resident_dc1768786b22', 'msg_ba3b94fa402e1d38768db2325a460b91', 'resident_4479b8264cb0', '2026-10-30 16:35:02.727000+08:00'),
    ('resident_dc1768786b22', 'msg_bce9e82475e8b5d3969691b2c6da2aae', 'resident_4479b8264cb0', '2026-10-30 16:12:49.972000+08:00'),
    ('resident_dc1768786b22', 'msg_c0c0ee46b7498761b1e763c676b24643', 'resident_4479b8264cb0', '2026-10-30 16:03:43.791000+08:00'),
    ('resident_dc1768786b22', 'msg_c133f3b894d349dfffe4eda175f0b4ca', 'resident_4479b8264cb0', '2026-10-30 17:51:27.554000+08:00'),
    ('resident_dc1768786b22', 'msg_d3effd6b8471ee05e6b501fcc8d7c0a4', 'resident_4479b8264cb0', '2026-10-30 15:13:39.739000+08:00'),
    ('resident_dc1768786b22', 'msg_d5eaff70cb55dc6ff5d64e72bbc5e2a9', 'resident_4479b8264cb0', '2026-10-30 17:21:57.889000+08:00'),
    ('resident_dc1768786b22', 'msg_da7c366e1d3d46320ad87e494ee28de2', 'resident_4479b8264cb0', '2026-10-30 17:14:26.944000+08:00'),
    ('resident_dc1768786b22', 'msg_ed6acb26434eebc5363be83f7d57f673', 'resident_4479b8264cb0', '2026-10-30 15:38:10.236000+08:00'),
    ('resident_dc1768786b22', 'msg_f1d76ce05d708240953da244d489ac76', 'resident_4479b8264cb0', '2026-10-30 17:31:30.877000+08:00'),
    ('resident_dc1768786b22', 'msg_f94c7739e298a3c1723d0c8e1a24c2af', 'resident_4479b8264cb0', '2026-10-30 16:42:33.341000+08:00'),
    ('resident_dc1768786b22', 'msg_fd08de3fac6c900bc696b091efcd3ca5', 'resident_4479b8264cb0', '2026-10-30 15:43:01.870000+08:00'),
    ('resident_dc1768786b22', 'msg_ffed4657e937c4d0cb8348b3397163d8', 'resident_4479b8264cb0', '2026-10-30 15:55:49.215000+08:00'),
    ('resident_dfc7781a9baa', 'msg_849c4c523a32d602661a8588ac007769', 'weihao', '2026-10-20 00:06:13.131000+08:00'),
    ('resident_dfc7781a9baa', 'msg_d7b00a7229c24fe32769f4e201ccff23', 'lukai', '2026-11-28 17:11:02.988000+08:00'),
)


def _expire_facades(cur):
    from collections import defaultdict
    from psycopg.types.json import Jsonb
    from management_portal.society_service.family.task_receipts import LEGACY_RECEIPTS
    from management_portal.execution.transaction_facts import message_business_refs

    if not _exists(cur, "family_residents"):
        return
    now = cur.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
    changes = defaultdict(list)
    trace = sql.Identifier(_database_schema("agent"), "agent_trace_ids")
    positions = sql.Identifier(_database_schema("agent"), "chat_positions")
    for rid, mid, sender, accepted in _FACADE_COHORT:
        eligible = cur.execute("""
            SELECT 1 FROM conversation_input_states s JOIN family_residents f USING(resident_id)
            WHERE s.resident_id=%s AND s.message_id=%s AND s.updated_at=%s::timestamptz
              AND s.state='queued' AND s.group_id IS NULL AND f.role='facade'
              AND NOT EXISTS (SELECT 1 FROM resident_mailbox WHERE resident_id=s.resident_id AND message_id=s.message_id)
              AND NOT EXISTS (SELECT 1 FROM resident_execution_work WHERE resident_id=s.resident_id AND input_message_id=s.message_id)
              AND NOT EXISTS (SELECT 1 FROM input_scopes WHERE resident_id=s.resident_id AND message_id=s.message_id)
              AND NOT EXISTS (SELECT 1 FROM trigger_path_steps WHERE node_id=s.resident_id AND input_message_id=s.message_id AND kind='resident')
              AND NOT EXISTS (SELECT 1 FROM family_relay_entries WHERE resident_id=s.resident_id AND message_id=s.message_id)
              AND NOT EXISTS (SELECT 1 FROM family_chat_inputs WHERE facade_id=s.resident_id AND message_id=s.message_id
                              AND (solo_member_id<>'' OR cardinality(muted_member_ids)>0))
            FOR UPDATE OF s""", (rid, mid, accepted)).fetchone()
        if not eligible:
            continue
        authors = cur.execute(sql.SQL("""SELECT DISTINCT p.actor_ref FROM {} a JOIN {} p ON p.sequence_id=a.trace_sequence_id
            WHERE a.agent_id=%s AND p.message_id=%s AND p.message_kind='user_message'""").format(trace, positions),
                              (rid, mid)).fetchall()
        if [row["actor_ref"] for row in authors] != [sender]:
            raise ValueError(f"Cannot prove original sender of {rid}/{mid}")
        refs = [f"family-{kind}/{rid}/message/{mid}" for kind in ("route","review")]
        pending = cur.execute(f"""WITH linked AS (
            SELECT resident_id,message_id FROM {message_business_refs()} placed WHERE business_ref=ANY(%s)
            UNION SELECT resident_id,message_id FROM resident_mailbox WHERE message_json->>'business_ref'=ANY(%s)
            UNION SELECT target_id,message_id FROM ({LEGACY_RECEIPTS}) receipts
                  WHERE facade_id=%s AND source_message_id=%s)
            SELECT 1 FROM linked LEFT JOIN conversation_input_states i USING(resident_id,message_id)
            WHERE i.state IS NULL OR i.state NOT IN ('completed','failed','cancelled') LIMIT 1""",
                              (refs, refs, rid, mid)).fetchone()
        if pending:
            continue
        error = {"reason":"facade_request_expired","message":"门面请求已过期"}
        cur.execute("UPDATE conversation_input_states SET state='cancelled',updated_at=%s,error_json=%s "
                    "WHERE resident_id=%s AND message_id=%s", (now, Jsonb(error), rid, mid))
        _input_event(cur, rid, mid, "cancelled", now, error)
        changes[sender].append((rid, mid))
    for sender, occurrences in changes.items():
        _expiry_notice(cur, sender, occurrences, now)


def _input_event(cur, rid, mid, state, now, error=None):
    from psycopg.types.json import Jsonb
    status = {"message_id": mid, "state": state, "updated_at": now.isoformat()}
    if error:
        status["error"] = error
    cur.execute("INSERT INTO conversation_states(resident_id) VALUES(%s) ON CONFLICT DO NOTHING", (rid,))
    row = cur.execute("UPDATE conversation_states SET cursor=cursor+1 WHERE resident_id=%s RETURNING cursor",
                      (rid,)).fetchone()
    cur.execute("""INSERT INTO conversation_events(resident_id,cursor,event_type,subject_id,occurred_at,payload_json)
                   VALUES(%s,%s,'resident.input.state.changed',%s,%s,%s)""",
                (rid,row["cursor"],mid,now,Jsonb({"input_state":status})))


def _expiry_notice(cur, sender, occurrences, now):
    import hashlib
    from psycopg.types.json import Jsonb
    from management_common.state import reads
    from management_portal.society_service.lineage import human_notifications
    from management_portal.society_service.lineage.data_mailbox import _encode_mailbox_message
    from management_portal.society_service.resident import held_infos, input_queue_domain

    digest = hashlib.sha256(("facade-expiry:" + sender + ":" + ",".join(mid for _,mid in occurrences)).encode()).hexdigest()
    body = "以下门面请求已过期。如仍需办理，可从原对话重新提出。\n" + "\n".join(
        f"{rid} / {mid}" for rid,mid in occurrences)
    if sender.startswith("resident_"):
        if not cur.execute("SELECT 1 FROM residents r WHERE resident_id=%s AND (to_jsonb(r)->>'deleted_at') IS NULL", (sender,)).fetchone():
            return
        bounds = cur.execute("SELECT count(*) AS n, coalesce(max(position),0)+1 AS pos FROM resident_mailbox "
                             "WHERE resident_id=%s AND place='info'", (sender,)).fetchone()
        if bounds["n"] >= held_infos.MAX_HELD_INFOS:
            raise ValueError(f"No free info slot for {sender}")
        mid = "msg_" + digest[:32]
        message = input_queue_domain.build_message("user", body, "portal", message_id=mid, created_at=now.isoformat())
        cur.execute("""INSERT INTO resident_mailbox(resident_id,message_id,place,position,group_id,author_id,
            accepted_at,updated_at,message_json,item_json) VALUES(%s,%s,'info',%s,'','portal',%s,%s,%s,%s)""",
                    (sender,mid,bounds["pos"],now,now,Jsonb(_encode_mailbox_message(held_infos._storage(message))),
                     Jsonb({"held_at": now.isoformat()})))
        cur.execute("""INSERT INTO conversation_input_states(resident_id,message_id,state,error_json,updated_at)
                       VALUES(%s,%s,'queued','{}',%s)""",(sender,mid,now))
        _input_event(cur,sender,mid,"queued",now)
        return
    users = sql.Identifier(_database_schema("portal_identity"), "user_accounts")
    if not cur.execute(sql.SQL("SELECT 1 FROM {} WHERE username=%s AND status<>'deleted'").format(users),
                       (sender,)).fetchone():
        return
    notice_id = "human_notice_" + digest[:16]
    item = human_notifications._normalize_notification(dict(id=notice_id,title="门面请求已过期", message=body,
        recipients=[sender], created_by="portal", created_at=now.isoformat()))
    row = cur.execute("SELECT notifications_json FROM lineage_human_notifications WHERE lineage_id IS NULL FOR UPDATE").fetchone()
    payload = row["notifications_json"] if row else {"schema":human_notifications.NOTIFICATION_SCHEMA,"notifications":[]}
    if len(payload["notifications"]) >= human_notifications.MAX_NOTIFICATIONS:
        raise ValueError("No free site notification slot without discarding historical notices")
    payload["notifications"].append(item)
    if row:
        cur.execute("UPDATE lineage_human_notifications SET notifications_json=%s WHERE lineage_id IS NULL",(Jsonb(payload),))
    else:
        cur.execute("INSERT INTO lineage_human_notifications(lineage_id,notifications_json) VALUES(NULL,%s)",(Jsonb(payload),))
    reads.alert(cur,[sender],reads.notification_key("",notice_id),notice_id)


def _fragment_items(cur):
    """Return deterministic requests for the project's Knowledge registration entry."""
    if cur.execute("SELECT 1 FROM lineage_fragment_attachments LIMIT 1").fetchone():
        raise ValueError("Lineage fragments contain attachments; archive them before cutover")
    rows = cur.execute("""SELECT f.*, l.project_id FROM lineage_fragments f
                          JOIN lineages l USING(lineage_id) ORDER BY f.fragment_id""").fetchall()
    for row in rows:
        from datetime import timezone
        source = row["fragment_id"]
        if not row["project_id"] or not row["created_by"] or row["content"] is None:
            raise ValueError(f"Fragment {source} lacks a project, author, or content")
        # Preserve exact author text between metadata and a provenance footer.
        def timestamp(column):
            value = row[column]
            return value.astimezone(timezone.utc).isoformat() if value is not None else ""
        title = "Lineage 笔记 · " + source
        body = (f"# {title}\n\n作者：{row['created_by']}\n创建时间：{timestamp('created_at')}\n"
                f"最后修改：{row['updated_by'] or ''} {timestamp('updated_at')}\n\n{row['content']}\n\n"
                f"来源：{row['lineage_id']} / {source}")
        yield source, {"project_id": row["project_id"], "title": title, "body": body}


def fragment_requests(conn):
    """Read-only preflight. Register these Knowledge resources before the DB transaction."""
    with conn.cursor(row_factory=dict_row) as cur:
        old = _scope(cur)
        requests = [{"source": source, "type": "concept", "payload": payload}
                    for source, payload in _fragment_items(cur)] if _exists(cur, "lineage_fragments") else []
        cur.execute("SELECT set_config('search_path',%s,true)", (old,))
        return requests


def _archive_checked_fragments(cur):
    if not _exists(cur, "lineage_fragments"):
        return
    from pathlib import Path
    from management_common.instance.locations import located_path
    from management_common.location_records import located_record
    from management_portal.resources.registry_store import collection_table
    from knowledge_board_lan.knowledge_source import _parse_front_matter

    table = sql.Identifier(_database_schema("resource_registry"), collection_table("knowledge"))
    for source, payload in _fragment_items(cur):
        # Registration chooses the ID. The generated title contains the original
        # fragment ID, so restrict the read to the corresponding registered files.
        rows = cur.execute(sql.SQL("""SELECT document_id, document_json FROM {}
            WHERE collection='knowledge' AND (strpos(document_json->>'directory', %s)>0
                  OR EXISTS (SELECT FROM jsonb_array_elements(CASE WHEN jsonb_typeof(document_json->'directories')='array'
                             THEN document_json->'directories' ELSE '[]'::jsonb END) AS d
                             WHERE strpos(d->>'path', %s)>0))
            FOR SHARE""").format(table), (source, source)).fetchall()
        if not rows:
            raise ValueError(f"Fragment {source} requires registered Knowledge entry")
        matches = []
        for row in rows:
            directory = located_record(row["document_json"])["directories"][0]
            path = Path(located_path(directory["path"]))
            metadata, body = _parse_front_matter(path.read_text(encoding="utf-8"))
            if metadata.get("project") != payload["project_id"]:
                continue
            # The provider stores the title in the filename and the first Markdown heading.
            title_slot = "__" + payload["title"].replace(" ", "_") + "__"
            heading = "# " + payload["title"]
            if title_slot not in path.name and body.lstrip().splitlines()[:1] != [heading]:
                continue
            if (metadata.get("kb_id") != row["document_id"] or metadata.get("type") != "concept"
                    or body.strip() != payload["body"]):
                raise ValueError(f"Knowledge entry {row['document_id']} does not preserve {source}")
            matches.append(row["document_id"])
        if len(matches) != 1:
            raise ValueError(f"Knowledge registration does not preserve a unique copy of {source}")
    _retire_graph_detail(cur, "lineage_fragment_attachments")
    _retire_graph_detail(cur, "lineage_fragments")


def migrate(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        old = _scope(cur)
        from .state_cutover_society_tasks import retain_family_work
        retain_family_work(cur)
        # Replace existing constraints before graph backfills enqueue deferred checks.
        _owned_foreign_keys(cur)
        if cur.execute("SELECT to_regclass('conversation_question_closures') AS t").fetchone()["t"]:
            _question_closures(cur)
        cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS conversation_closed_slot_idx
                       ON conversation_events(resident_id,subject_id) WHERE event_type='conversation.message.updated'
                       AND payload_json @> '{"question_card_closed":true}'""")
        if _exists(cur, "family_chat_inputs") and not cur.execute(
                "SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('family_chat_inputs') "
                "AND conname='family_chat_inputs_nondefault'").fetchone():
            cur.execute("DELETE FROM family_chat_inputs WHERE muted_member_ids='{}' AND solo_member_id=''")
            cur.execute("ALTER TABLE family_chat_inputs ADD CONSTRAINT family_chat_inputs_nondefault "
                        "CHECK(cardinality(muted_member_ids)>0 OR solo_member_id<>'')")
        _archive_checked_fragments(cur)
        _program_work(cur)
        _resident_domains(cur)
        _graph(cur)
        _family_and_lineage(cur)
        _creation_backlog(cur)
        _resident_lifecycle_tasks(cur)
        _expire_facades(cur)
        _boards(cur)
        if _has_soft_owners(cur):
            _historical_deletions(cur)
        if _exists(cur, "lineage_deletion_operations"):
            if cur.execute("SELECT 1 FROM lineage_deletion_operations LIMIT 1").fetchone():
                raise ValueError("Resolve active Lineage deletion before switching its owner")
            cur.execute("DROP TABLE lineage_deletion_operations")
        _workspace_fences(cur)
        cur.execute("DROP VIEW IF EXISTS resident_deletion_facts")
        if _has_soft_owners(cur):
            _remove_soft_columns(cur)
        if _exists(cur, "trigger_paths") and _exists(cur, "blackboard_entries"):
            from management_common.state.registry import install_notifications
            from management_portal.society_service.state_inventory import STATE as SOCIETY_STATE
            install_notifications(conn, (SOCIETY_STATE,))
            from management_portal.society_service.lineage import snapshot_cache
            snapshot_cache.install(conn, _database_schema("society"))
        cur.execute("DROP TABLE IF EXISTS lineage_drafts, family_dispatch_dispositions")
        _scope(cur, "resident_context")
        _context(cur)
        cur.execute("SELECT set_config('search_path',%s,true)", (old,))


def verify(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        old = _scope(cur)
        for name in ("lineage_fragments", "lineage_fragment_attachments", "portal_human_notifications", "family_maintenance_policy", "project_lineage_entries",
                     "lineage_decision_nodes", "lineage_observation_targets", "lineage_resident_nodes",
                     "context_absorption_work", *_PROGRAM_ROWS, "conversation_question_closures", "lineage_drafts", "family_dispatch_dispositions"):
            if cur.execute("SELECT to_regclass(%s) AS t", (name,)).fetchone()["t"]:
                raise ValueError(f"Retired table remains: {name}")
        if not cur.execute("SELECT to_regclass('conversation_closed_slot_idx') AS t").fetchone()["t"]:
            raise ValueError("Missing question closure uniqueness index")
        for table in ("resident_lifecycle_operations","resident_workspace_transfers","lineage_deletion_operations", "resident_deletion_facts"):
            if _exists(cur, table):
                raise ValueError("Retired Society relation remains: " + table)
        remaining = cur.execute("""SELECT table_name,column_name FROM information_schema.columns
            WHERE table_schema=current_schema()
              AND table_name IN ('lineages','residents','lineage_nodes','lineage_edges','families')
              AND column_name IN ('deleted_at','deleted_by','historical_project_id') LIMIT 1""").fetchone()
        if remaining:
            raise ValueError(f"Retired Society deletion column remains: {remaining}")
        if cur.execute("SELECT 1 FROM pg_constraint WHERE contype='f' AND conrelid=to_regclass('conversation_states') "
                       "AND confrelid=to_regclass('residents')").fetchone():
            raise ValueError("Conversation history still cascades from a Resident")
        _scope(cur, "resident_context")
        for name in ("work_summary_layers", "snapshots", "resident_embeddings", "routing_eval_cases", "routing_eval_submissions"):
            if cur.execute("SELECT to_regclass(%s) AS t", (name,)).fetchone()["t"]:
                raise ValueError(f"Retired context table remains: {name}")
        cur.execute("SELECT set_config('search_path',%s,true)", (old,))
