"""Prove original permanent facts and Fork history within one offline transaction."""

import hashlib
from collections import defaultdict

from management_common.async_questions import question_answer_id
from psycopg import sql
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from .state_cutover_society import _FACADE_COHORT, _HISTORICAL_FORK_KEYS

# A heap version cannot be recycled while the capturing transaction is open.
# The unchanged relation, descriptor and exact (ctid,xmin) set prove that every
# original tuple still holds all its fields, including large TOAST bodies.
# Unplanned rewrites (including no-op UPDATEs) deliberately fail closed.
IMMUTABLE = (
    "society.trigger_paths",
    "society.trigger_path_steps",
    "execution_runtime.executions",
    "agent.segments",
    "agent.payloads",
    "agent.compaction_items",
    "agent.compaction_parts",
    "agent.segment_relations",
    "agent.sequence_prefixes",
    "agent.sequence_members",
    "agent.sequences",
    "agent.agent_artifacts",
    "agent.operation_positions",
    "agent.execution_inputs",
    "agent.chat_transform_sources",
    "agent.chat_message_positions",
    "agent.provider_sessions",
    "agent.provider_bindings",
)
LOGICAL = {
    "agent.agents": ("agent_id",),
    "agent.agent_operations": ("operation_id",),
    "agent.executions": ("execution_id",),
    "society.conversation_events": ("resident_id", "cursor"),
    "society.conversation_states": ("resident_id",),
    "society.conversation_input_states": ("resident_id", "message_id"),
    "business_tasks.tasks": ("kind", "task_id"),
}
FILTER = {
    "agent.agent_operations": " WHERE kind NOT IN ('operation_relation','subscription_native_link')"
}
OMIT = {"society.conversation_states": {"runtime_settings_json"}}


def _image(table):
    return "ph_" + table.replace(".", "_")


def _columns(c, table):
    return [
        row[0]
        for row in c.execute(
            """SELECT attname FROM pg_attribute
        WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum""",
            (table,),
        )
    ]


def _descriptor(c, table):
    return c.execute(
        """SELECT jsonb_build_array(t.oid, pg_relation_filenode(t.oid),
        t.reltoastrelid,pg_relation_filenode(nullif(t.reltoastrelid,0)),
        (SELECT jsonb_agg(jsonb_build_array(a.attnum,a.attname,a.atttypid,a.atttypmod,
         a.attcollation,a.attisdropped,a.atthasmissing,a.attmissingval::text,a.attgenerated)
         ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid=t.oid AND a.attnum>0))
        FROM pg_class t WHERE oid=%s::regclass AND relkind='r' AND relam=(SELECT oid FROM pg_am WHERE amname='heap')
        AND NOT EXISTS(SELECT FROM pg_inherits WHERE inhparent=t.oid)""",
        (table,),
    ).fetchone()[0]


def _names(fields, alias=None):
    return sql.SQL(", ").join(
        sql.Identifier(alias, name) if alias else sql.Identifier(name)
        for name in fields
    )


def _capture(c, table):
    source = sql.Identifier(*table.split("."))
    if table in IMMUTABLE:
        c.execute(
            "INSERT INTO ph_heap VALUES (%s,%s)", (table, Jsonb(_descriptor(c, table)))
        )
        query = sql.SQL(
            "SELECT ctid AS pos,xmin::text::bigint AS version FROM {}"
        ).format(source)
    else:
        fields = [
            name for name in _columns(c, table) if name not in OMIT.get(table, ())
        ]
        query = sql.SQL("SELECT {} FROM {} {}").format(
            _names(fields), source, sql.SQL(FILTER.get(table, ""))
        )
    c.execute(
        sql.SQL("CREATE TEMP TABLE {} ON COMMIT DROP AS ").format(
            sql.Identifier(_image(table))
        )
        + query
    )


def _append_event(c, rid, kind, subject, at, payload):
    row = c.execute(
        """UPDATE ph_society_conversation_states SET cursor=cursor+1
        WHERE resident_id=%s RETURNING cursor""",
        (rid,),
    ).fetchone()
    if row is None:
        raise ValueError("Missing original conversation head for migration event")
    c.execute(
        """INSERT INTO ph_society_conversation_events
        (resident_id,cursor,event_type,subject_id,occurred_at,payload_json,routing_obsolete)
        VALUES(%s,%s,%s,%s,%s,%s,false)""",
        (rid, row[0], kind, subject, at, Jsonb(payload)),
    )


def _closures(c):
    rows = c.execute("""SELECT resident_id,answer_message_id,closed_at,closed_by
        FROM society.conversation_question_closures ORDER BY resident_id,closed_at,answer_message_id""")
    closures = {(rid, mid): (at, actor) for rid, mid, at, actor in rows}
    for (
        rid,
        cursor,
        subject,
    ) in c.execute("""SELECT resident_id,cursor,subject_id FROM ph_society_conversation_events
        WHERE event_type='conversation.message.updated' AND payload_json @> '{"question_card_closed":true}'""").fetchall():
        answer = question_answer_id(rid, subject)
        at, actor = closures.pop((rid, answer))
        c.execute(
            """UPDATE ph_society_conversation_events SET subject_id=%s,occurred_at=%s,
            payload_json=payload_json||jsonb_build_object('closed_by',%s::text)
            WHERE resident_id=%s AND cursor=%s""",
            (answer, at, actor, rid, cursor),
        )
    for (rid, mid), (at, actor) in closures.items():
        _append_event(
            c,
            rid,
            "conversation.message.updated",
            mid,
            at,
            {"question_card_closed": True, "closed_by": actor},
        )


def _clock(c):
    return c.execute("SELECT transaction_timestamp()").fetchone()[0]


def _tasks(connection, c, at):
    """Derive existing tasks' expected fields from the pre-cutover owner records."""
    from management_portal.resources.creation import creation_operation_key
    from management_portal.resources.lifecycle_tasks import registration_evidence

    c.execute("""UPDATE ph_business_tasks_tasks SET last_error=CASE WHEN payload->>'legacy'='true'
        THEN 'Historical summary input awaits its original deadline'
        ELSE 'Previous summary observation did not finish; awaiting next confirmation' END
        WHERE kind='paper-summary' AND state='queued' AND ended_at IS NULL AND attempts>0 AND coalesce(last_error,'')=''""")
    c.execute("""UPDATE ph_business_tasks_tasks t SET merge_key=r.cache_key FROM paper.reader_translation_tasks r
        WHERE t.kind='paper-translation' AND t.task_id=r.task_id""")
    c.execute("""UPDATE ph_business_tasks_tasks SET payload=payload #- '{change,before,text}' #- '{change,after,text}'
        WHERE kind='resource-file-change' AND state IN ('succeeded','cancelled','failed')""")
    with connection.cursor(row_factory=dict_row) as records:
        for r in records.execute("""SELECT o.*,t.state AS old_state,t.last_error AS old_error
            FROM resource_release.resource_registration_operations o JOIN ph_business_tasks_tasks t
            ON t.kind='resource-registration' AND t.task_id=o.operation_id""").fetchall():
            state = r["old_state"]
            if r["completed"]:
                state = "succeeded"
            elif (
                r["failed"]
                or r["review_required"]
                or r["deleted"]
                or state not in ("queued", "running", "expiring", "failed", "cancelled")
            ):
                state = "failed"
            reason = r["last_registration_error"] or r["old_error"] or ""
            if state == "failed" and not reason:
                evidence = registration_evidence(records, r)
                reason = (
                    "Registration requires owner review: " + ", ".join(evidence)
                    if evidence
                    else "Registration expired without owner"
                )
            terminal = state in ("succeeded", "failed", "cancelled")
            facts = {
                key: r[key]
                for key in ("scope_id", "resource_id", "resource_type", "fingerprint")
            }
            c.execute(
                """UPDATE ph_business_tasks_tasks SET created_at=%s,actor=%s,subject=%s,payload=%s,
                state=%s,last_error=%s,ended_at=CASE WHEN %s THEN coalesce(ended_at,%s) END,
                lease_owner=CASE WHEN NOT %s THEN lease_owner END,lease_until=CASE WHEN NOT %s THEN lease_until END
                WHERE kind='resource-registration' AND task_id=%s""",
                (
                    r["created_at"],
                    r["actor"],
                    r["resource_id"],
                    Jsonb(facts),
                    state,
                    reason,
                    terminal,
                    at,
                    terminal,
                    terminal,
                    r["operation_id"],
                ),
            )
    rows = c.execute(
        """SELECT t.task_id,r.actor,r.operation_id,r.aborted,r.cleanup_complete,r.completed
        FROM ph_business_tasks_tasks t JOIN directory_lifecycle.society_creation_intents i ON i.operation_id=t.task_id
        LEFT JOIN directory_lifecycle.resource_creations r ON r.resource_id=i.snapshot->>'resident_id'
        WHERE t.kind='resource-fork-creation' AND t.task_id=ANY(%s) AND t.state='queued'
        AND t.lease_owner IS NULL AND t.cancel_requested_at IS NULL AND coalesce(i.snapshot->>'resident_id','')<>''
        AND NOT EXISTS(SELECT FROM society.residents s WHERE s.resident_id=i.snapshot->>'resident_id')""",
        (list(_HISTORICAL_FORK_KEYS),),
    ).fetchall()
    dispositions = {}
    for key, actor, operation, aborted, clean, completed in rows:
        if not operation:
            reason = "Fork has neither a directory creation journal nor a registered Resident"
        elif (
            aborted
            and clean
            and not completed
            and creation_operation_key(actor, key) == operation
        ):
            reason = "Fork directory creation was aborted and cleanup completed"
        else:
            continue
        dispositions[key] = reason
        c.execute(
            """UPDATE ph_business_tasks_tasks SET state='failed',updated_at=%s,ended_at=%s,last_error=%s
            WHERE kind='resource-fork-creation' AND task_id=%s""",
            (at, at, reason, key),
        )

    _creation_attempts(c, dispositions)


def _creation_attempts(c, dispositions):
    from management_portal.resources.creation import creation_operation_key
    from management_portal.society_service import creation_intents

    rows = c.execute(
        """SELECT i.operation_id,i.request,i.scope_id,i.snapshot,t.kind,t.actor,
        j.actor,j.operation_id FROM directory_lifecycle.society_creation_intents i
        JOIN ph_business_tasks_tasks t ON t.task_id=i.operation_id AND t.kind=ANY(%s)
        LEFT JOIN directory_lifecycle.resource_creations j ON j.resource_id=coalesce(
            i.snapshot->>'resident_id',i.snapshot#>>'{record,resident_id}',i.snapshot->>'lineage_id','')""",
        (list(creation_intents.KINDS),),
    ).fetchall()
    for key, request, scope, snapshot, kind, actor, creator, journal in rows:
        if kind != creation_intents.task_kind(key):
            continue
        if key in dispositions:
            snapshot = {**snapshot, "expiry_review": dispositions[key]}
        owner = (
            actor
            or creator
            or (snapshot.get("record") or {}).get("created_by")
            or (snapshot.get("lineage") or {}).get("created_by")
            or request.get("actor")
        )
        facts = {
            "society_creation": True,
            "request": request,
            "scope_id": scope,
            "allocation": {
                k: v for k, v in snapshot.items() if k in creation_intents.FROZEN_FIELDS
            },
            "journal_id": creation_operation_key(owner, key) if owner else None,
        }
        checkpoint = {
            k: v for k, v in snapshot.items() if k not in creation_intents.FROZEN_FIELDS
        }
        closed = any(
            snapshot.get(k) for k in ("completed", "cancellation", "expiry_review")
        )
        progress = (
            {"society_checkpoint": checkpoint}
            if checkpoint and not closed and not journal
            else {}
        )
        result = {"society_checkpoint": checkpoint} if closed else {}
        c.execute(
            """UPDATE ph_business_tasks_tasks SET payload=%s,subject=%s,
            progress=progress||%s,result_ref=result_ref||%s WHERE kind=%s AND task_id=%s""",
            (
                Jsonb(facts),
                creation_intents.subject(snapshot),
                Jsonb(progress),
                Jsonb(result),
                kind,
                key,
            ),
        )


# These views define the observable order and the reconstruction of split payloads.
VIEWS = (
    "agent.agent_trace_ids",
    "agent.sequence_segments",
    "agent.sequence_member_keys",
    "agent.segment_relation_ids",
    "agent.positioned_operations",
    "agent.payloads_read",
)


def _views(c):
    old_path = c.execute("SHOW search_path").fetchone()[0]
    c.execute("SET LOCAL search_path TO pg_catalog")
    definitions = {
        view: c.execute(
            "SELECT pg_get_viewdef(%s::regclass,false)", (view,)
        ).fetchone()[0]
        for view in VIEWS
    }
    c.execute("SELECT set_config('search_path',%s,true)", (old_path,))
    return definitions


def _require_transaction(connection):
    if connection.autocommit:
        raise ValueError("Permanent history comparison requires an outer transaction")


def capture(connection):
    _require_transaction(connection)
    with connection.cursor(row_factory=tuple_row) as c:
        c.execute(
            "CREATE TEMP TABLE ph_heap (relation text PRIMARY KEY, descriptor jsonb) ON COMMIT DROP"
        )
        c.execute(
            "INSERT INTO ph_heap VALUES ('view definitions',%s)", (Jsonb(_views(c)),)
        )
        for table in (*IMMUTABLE, *LOGICAL):
            _capture(c, table)
        for table, keys in LOGICAL.items():
            c.execute(
                sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(
                    sql.Identifier(_image(table)), _names(keys)
                )
            )
        _closures(c)
        at = _clock(c)
        _tasks(connection, c, at)
        _facades(c, at)


def _facades(c, at):
    from management_portal.execution.transaction_facts import message_business_refs
    from management_portal.society_service.family.task_receipts import LEGACY_RECEIPTS

    path = c.execute("SHOW search_path").fetchone()[0]
    c.execute("SET LOCAL search_path TO pg_temp,society,public")
    notices = defaultdict(list)
    error = {"reason": "facade_request_expired", "message": "门面请求已过期"}
    for rid, mid, sender, accepted in _FACADE_COHORT:
        eligible = c.execute(
            """SELECT 1 FROM conversation_input_states s JOIN family_residents f USING(resident_id)
            WHERE s.resident_id=%s AND s.message_id=%s AND s.updated_at=%s::timestamptz
            AND s.state='queued' AND s.group_id IS NULL AND f.role='facade'
            AND NOT EXISTS (SELECT FROM resident_mailbox WHERE (resident_id,message_id)=(s.resident_id,s.message_id))
            AND NOT EXISTS (SELECT FROM resident_execution_work WHERE (resident_id,input_message_id)=(s.resident_id,s.message_id))
            AND NOT EXISTS (SELECT FROM input_scopes WHERE (resident_id,message_id)=(s.resident_id,s.message_id))
            AND NOT EXISTS (SELECT FROM trigger_path_steps WHERE (node_id,input_message_id)=(s.resident_id,s.message_id) AND kind='resident')
            AND NOT EXISTS (SELECT FROM family_relay_entries WHERE (resident_id,message_id)=(s.resident_id,s.message_id))
            AND NOT EXISTS (SELECT FROM family_chat_inputs WHERE (facade_id,message_id)=(s.resident_id,s.message_id)
                            AND (solo_member_id<>'' OR cardinality(muted_member_ids)>0))""",
            (rid, mid, accepted),
        ).fetchone()
        if not eligible:
            continue
        refs = [f"family-{kind}/{rid}/message/{mid}" for kind in ("route", "review")]
        pending = c.execute(
            f"""WITH linked AS (
            SELECT resident_id,message_id FROM {message_business_refs()} placed WHERE business_ref=ANY(%s)
            UNION SELECT resident_id,message_id FROM resident_mailbox WHERE message_json->>'business_ref'=ANY(%s)
            UNION SELECT target_id,message_id FROM ({LEGACY_RECEIPTS}) receipts WHERE facade_id=%s AND source_message_id=%s)
            SELECT 1 FROM linked LEFT JOIN conversation_input_states i USING(resident_id,message_id)
            WHERE i.state IS NULL OR i.state NOT IN ('completed','failed','cancelled') LIMIT 1""",
            (refs, refs, rid, mid),
        ).fetchone()
        if not pending:
            c.execute(
                """DELETE FROM ph_agent_agent_operations WHERE kind='open_input_binding' AND
                operation_id=%s""",
                ("open_binding:input:" + rid + ":" + mid,),
            )
            c.execute(
                """UPDATE ph_society_conversation_input_states SET state='cancelled',updated_at=%s,error_json=%s
                WHERE resident_id=%s AND message_id=%s""",
                (at, Jsonb(error), rid, mid),
            )
            _append_event(
                c,
                rid,
                "resident.input.state.changed",
                mid,
                at,
                {
                    "input_state": {
                        "message_id": mid,
                        "state": "cancelled",
                        "updated_at": at.isoformat(),
                        "error": error,
                    }
                },
            )
            notices[sender].append(mid)
    for sender, mids in notices.items():
        if (
            not sender.startswith("resident_")
            or c.execute(
                """SELECT 1 FROM society.residents
            WHERE resident_id=%s AND deleted_at IS NULL""",
                (sender,),
            ).fetchone()
            is None
        ):
            continue
        digest = hashlib.sha256(
            ("facade-expiry:" + sender + ":" + ",".join(mids)).encode()
        ).hexdigest()
        mid = "msg_" + digest[:32]
        c.execute(
            """INSERT INTO ph_society_conversation_input_states(resident_id,message_id,state,error_json,updated_at)
            VALUES(%s,%s,'queued','{}',%s)""",
            (sender, mid, at),
        )
        c.execute(
            """INSERT INTO ph_agent_agent_operations(operation_id,kind,agent_id,session_ref,created_at,data_json)
            VALUES(%s,'open_input_binding',%s,'',%s,'{}')""",
            ("open_binding:input:" + sender + ":" + mid, sender, at),
        )
        _append_event(
            c,
            sender,
            "resident.input.state.changed",
            mid,
            at,
            {
                "input_state": {
                    "message_id": mid,
                    "state": "queued",
                    "updated_at": at.isoformat(),
                }
            },
        )
    c.execute("SELECT set_config('search_path',%s,true)", (path,))


def _compare(c, table):
    source = sql.Identifier(*table.split("."))
    image = sql.Identifier("pg_temp", _image(table))
    if table in IMMUTABLE:
        saved = c.execute(
            "SELECT descriptor FROM pg_temp.ph_heap WHERE relation=%s", (table,)
        ).fetchone()
        if not saved or saved[0] != _descriptor(c, table):
            raise RuntimeError(f"Permanent heap or columns changed: {table}")
        query = sql.SQL("""SELECT 1 FROM {} o FULL JOIN
            (SELECT ctid AS pos,xmin::text::bigint AS version FROM {}) n USING(pos)
            WHERE o.version IS DISTINCT FROM n.version LIMIT 1""").format(image, source)
    else:
        keys = LOGICAL[table]
        fields = _columns(c, "pg_temp." + _image(table))
        # The migration can add tasks. All original tasks must survive intact.
        join = sql.SQL("LEFT JOIN" if table == "business_tasks.tasks" else "FULL JOIN")
        query = sql.SQL("""SELECT 1 FROM {} o {} (SELECT {} FROM {}) n USING({})
            WHERE ROW({}) IS DISTINCT FROM ROW({}) LIMIT 1""").format(
            image,
            join,
            _names(fields),
            source,
            _names(keys),
            _names(fields, "o"),
            _names(fields, "n"),
        )
    if c.execute(query).fetchone():
        raise RuntimeError(f"Permanent history differs: {table}")


def compare(connection):
    _require_transaction(connection)
    with connection.cursor(row_factory=tuple_row) as c:
        saved = c.execute(
            "SELECT descriptor FROM pg_temp.ph_heap WHERE relation='view definitions'"
        ).fetchone()
        if not saved or saved[0] != _views(c):
            raise RuntimeError("Permanent trace or payload view changed")
        for table in (*IMMUTABLE, *LOGICAL):
            _compare(c, table)
