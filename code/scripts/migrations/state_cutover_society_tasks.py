"""Move the Society queues in the caller's offline cutover transaction."""
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.tasks.kinds import declaration
from management_common.tasks.schema import schema
from management_portal.society_service import background_tasks as tasks
from management_portal.society_service.family.resource_projection import KIND as PROJECTION


# SQL expressions read the locked legacy row. Deadlines absent in the source
# use the task kind's lifetime from cutover, including very old Effect pins.
SOURCES = {
    "collaboration_projection_work": (PROJECTION, ("resource_id",)),
    "effect_recovery_cleanup": (tasks.EFFECT, ("lineage_id", "activation_key")),
    "user_pending_request_repairs": (tasks.REPAIR, ("resident_id", "message_id")),
    "family_input_duties": (tasks.DUTY, ("family_id", "resident_id", "message_id", "kind")),
    "family_recovery_notices": (tasks.NOTICE, ("family_id",)),
}


def retain_family_work(cur):
    """Detach only the legacy cascade edges before Society retires historical owners.

    Their source rows must survive until the caller invokes migrate after Society.
    The ordinary cutover drops both source tables in the maintenance window.
    """
    for name in ("family_input_duties", "family_recovery_notices"):
        for row in cur.execute("""SELECT conname FROM pg_constraint
            WHERE conrelid=to_regclass(%s) AND contype='f' AND confdeltype='c'
            AND confrelid IN (to_regclass('families'),to_regclass('family_residents'))""", (name,)).fetchall():
            cur.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                sql.Identifier(name), sql.Identifier(row["conname"])))


def _move(cur, name, kind, keys):
    relation = sql.Identifier(_database_schema("society"), name).as_string(cur.connection)
    if not cur.execute("SELECT to_regclass(%s) AS r", (relation,)).fetchone()["r"]:
        return
    cur.execute(f"LOCK TABLE {relation} IN ACCESS EXCLUSIVE MODE")
    key = "jsonb_build_array(" + ",".join(keys) + ")"
    facts = f"jsonb_build_object('key',{key})"
    deadline, due, created = "now()+%(lifetime)s", "now()", "now()"
    lease, attempts, state, ended, result = "NULL::text", "0", "'queued'", "NULL::timestamptz", "'{}'::jsonb"
    order, merge = "NULL::text", "NULL::text"
    if kind == PROJECTION:
        facts = "jsonb_build_object('resource_id',resource_id,'stream','collaboration:'||resource_id)"
        order, merge = "'collaboration:'||resource_id", "resource_id"
        due, lease = "available_at", "nullif(lease_token,'')"
    elif kind == tasks.EFFECT:
        facts += " || jsonb_build_object('instructions',instructions_json)"
        created = "created_at"
    elif kind == tasks.DUTY:
        facts += " || jsonb_build_object('attempts',attempts,'review_until',review_until,'frozen_notice',frozen_notice,'status',status)"
        merge = key + "::text"
        facts += f" || jsonb_build_object('identity',{merge})"
        deadline, due, attempts = "expires_at", "coalesce(due_at,expires_at)", "attempts"
        lease = "nullif(lease,'')"
        state = "CASE WHEN status='reviewed' THEN 'succeeded' ELSE 'queued' END"
        ended = "CASE WHEN status='reviewed' THEN now() END"
        result = "CASE WHEN status='reviewed' THEN jsonb_build_object('status',status) ELSE '{}'::jsonb END"
    elif kind == tasks.NOTICE:
        merge = "jsonb_build_array(family_id,resident_id,message_id,'recovery_notice')::text"
        facts += f" || jsonb_build_object('identity',{merge})"
        deadline = due = "expires_at"
        facts += " || (to_jsonb(r)-'family_id'-'expires_at')"
    query = f"""SELECT %(kind)s::text AS kind, 'cutover:'||{key}::text AS task_id,
        'SocietyService' AS owner_service,{keys[0]} AS subject,{facts} AS payload,
        {deadline} AS deadline_at,{due} AS next_attempt_at,{created} AS created_at,
        CASE WHEN {lease} IS NOT NULL THEN 'running' ELSE {state} END AS state,
        {lease} AS lease_owner, CASE WHEN {lease} IS NOT NULL THEN {due} END AS lease_until,
        {attempts} AS attempts,{ended} AS ended_at,{result} AS result_ref,
        {order} AS order_key,{merge} AS merge_key FROM {relation} r"""
    args = {"kind": kind, "lifetime": declaration(kind).lifetime}
    fields = ("kind,task_id,owner_service,subject,payload,deadline_at,next_attempt_at,created_at,state,"
              "lease_owner,lease_until,attempts,ended_at,result_ref,order_key,merge_key")
    target = schema() + ".tasks"
    cur.execute(f"INSERT INTO {target}({fields}) {query}", args)
    if cur.execute(f"SELECT 1 FROM (({query}) EXCEPT SELECT {fields} FROM {target} WHERE kind=%(kind)s) "
                   "AS missing LIMIT 1", args).fetchone():
        raise ValueError(f"Incomplete Society task mapping for {name}")
    cur.execute(f"DROP TABLE {relation}")


def migrate(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        for name, (kind, keys) in SOURCES.items():
            _move(cur, name, kind, keys)


def verify(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        for name in SOURCES:
            relation = sql.Identifier(_database_schema("society"), name).as_string(conn)
            if cur.execute("SELECT to_regclass(%s) AS r", (relation,)).fetchone()["r"]:
                raise ValueError(f"Retired Society table remains: {name}")
