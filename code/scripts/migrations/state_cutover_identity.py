"""Identity and instruction receipts cutover. The caller owns the transaction."""
from psycopg import sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.canonical_json import canonical_json_digest
from management_portal.permission_system.scheme.repository import source_digest
from management_portal.permission_system.scheme.compiler import rules_digest

from management_portal.hatg.receipt_schema import SERVICE_SCHEMAS


def _exists(conn, relation):
    return conn.execute("SELECT to_regclass(%s)", (relation,)).fetchone()[0] is not None


def _require_empty(conn, query, error):
    if conn.execute(query).fetchone() is not None:
        raise ValueError(error)


def _receipts(cur):
    guards = f"{_database_schema('instruction_receipts')}.instruction_retry_guards"
    transfer = None
    for schema in SERVICE_SCHEMAS.values():
        table = sql.Identifier(_database_schema(schema), "instruction_executions")
        cur.execute(sql.SQL("CREATE INDEX IF NOT EXISTS instruction_executions_executing_idx ON {}"
                             " (instruction_id) WHERE status='executing'").format(table))
        cur.execute(sql.SQL("CREATE INDEX IF NOT EXISTS instruction_executions_expired_idx ON {}"
                             " (updated_at) WHERE status='expired'").format(table))
    if _exists(cur, guards):
        from . import state_cutover_guards
        transfer = state_cutover_guards.retire(cur.connection)
    cur.execute(sql.SQL("""UPDATE {}
                    SET references_json=references_json-'value'-'previous_value'
                    WHERE instruction='UpdateSharedState' AND status='committed'
                      AND references_json ?| ARRAY['value','previous_value']""").format(
        sql.Identifier(_database_schema('society'), 'instruction_executions')))
    return transfer


RETIRED_INSTRUCTIONS = {
    "ApplyArchiveDrafts",
    "CorrectResourceLifecycleAssociation",
    "CreateKnowledgeArchive",
    "DeleteKnowledgeArchive",
    "GenerateArchiveDrafts",
    "GetKnowledgeArchive",
    "ListBackendRoles",
    "ListKnowledgeArchives",
    "RelayMessage",
    "SaveArchiveDraft",
    "SearchRoutingEvalResidents",
    "SendKnowledgeArchiveMessage",
    "SetPermissionSystemEnabled",
    "SubmitRoutingEvalCorrection",
    "UpdateArchiveCandidates",
    "UpdateBackendRole",
}

def _current_rules(document):
    """Remove only placements and decisions for retired resources or instructions."""
    nodes = document["trees"]["R"]["nodes"]
    removed = {"@project_deliverable", "@deliverable_drafts"} | {
        n["id"] for n in nodes if n.get("each") == "deliverable"
    }
    live_nodes = [n for n in nodes if n["id"] not in removed]
    for node in live_nodes:
        if node.get("parent") in removed or node.get("otherwise") in removed:
            raise ValueError("A surviving custom permission placement depends on a retired deliverable placement")
    instructions = {k: v for k, v in document["instructions"].items()
                    if k.split(":", 1)[0] not in RETIRED_INSTRUCTIONS}
    if any(isinstance(slot, dict) and slot.get("r") in removed for slot in instructions.values()):
        raise ValueError("An active custom instruction targets a retired deliverable placement")
    entries = [entry for entry in document["entries"] if entry.get("r") not in removed]
    return {**document, "entries": entries, "instructions": instructions,
            "trees": {**document["trees"], "R": {**document["trees"]["R"], "nodes": live_nodes}}}


def _retire_policy(conn):
    for table, column in (("schemes", "document"), ("scheme_sources", "rules"), ("scheme_instances", "rules")):
        for scheme_id, document in conn.execute(f"SELECT scheme_id,{column} FROM permission.{table} "
                                                f"WHERE {column} IS NOT NULL").fetchall():
            current = _current_rules(document)
            if current == document:
                continue
            if table == "schemes":
                conn.execute("UPDATE permission.schemes SET document=%s,version=version+1 WHERE scheme_id=%s",
                             (Jsonb(current), scheme_id))
            elif table == "scheme_sources":
                conn.execute("UPDATE permission.scheme_sources SET rules=%s,digest=%s WHERE scheme_id=%s",
                             (Jsonb(current), source_digest(current), scheme_id))
            else:
                conn.execute("UPDATE permission.scheme_instances SET rules=%s,rules_digest=%s WHERE scheme_id=%s",
                             (Jsonb(current), rules_digest(current), scheme_id))
    for documents, decisions in conn.execute("SELECT documents,decisions FROM permission.published_builtins").fetchall():
        current = {key: _current_rules(doc) for key, doc in documents.items()}
        active = {k: v for k, v in decisions.items() if k not in RETIRED_INSTRUCTIONS}
        if documents != current or decisions != active:
            conn.execute("UPDATE permission.published_builtins SET documents=%s,decisions=%s,digest=%s WHERE singleton",
                         (Jsonb(current), Jsonb(active), canonical_json_digest({"documents":current,"decisions":active})))
    conn.execute("""DELETE FROM permission.scheme_entries WHERE r_node IN ('@project_deliverable','@deliverable_drafts')
                    OR r_node ~ '^deliverable_[0-9a-f]{12}$'""")
    conn.execute("""DELETE FROM permission.scheme_nodes WHERE tree='R' AND (kind='deliverable'
                    OR id IN ('@project_deliverable','@deliverable_drafts') OR id ~ '^deliverable_[0-9a-f]{12}$')""")
    conn.execute("DELETE FROM permission.scheme_objects WHERE object_id ~ '^deliverable_[0-9a-f]{12}$'")


def _schemes(conn):
    conn.execute("""
        ALTER TABLE permission.state
            ADD COLUMN IF NOT EXISTS scheme_id text NOT NULL DEFAULT 'default',
            ADD COLUMN IF NOT EXISTS selected_by text,
            ADD COLUMN IF NOT EXISTS selected_at timestamptz
    """)
    if _exists(conn, "permission.active_scheme"):
        conn.execute("""INSERT INTO permission.state(singleton,version,path_version,scheme_id,selected_by,selected_at)
            SELECT singleton,0,0,scheme_id,selected_by,selected_at FROM permission.active_scheme
            ON CONFLICT(singleton) DO UPDATE SET scheme_id=excluded.scheme_id, selected_by=excluded.selected_by,
                                                selected_at=excluded.selected_at""")
        _require_empty(conn, """SELECT singleton,scheme_id,selected_by,selected_at FROM permission.active_scheme
                                EXCEPT SELECT singleton,scheme_id,selected_by,selected_at FROM permission.state""",
                       "Active scheme selection changed during conversion")
        conn.execute("DROP TABLE permission.active_scheme")
    conn.execute("""
        ALTER TABLE permission.scheme_sources
            ALTER COLUMN source_scheme_id DROP NOT NULL, ALTER COLUMN rules DROP NOT NULL,
            ALTER COLUMN digest DROP NOT NULL, ALTER COLUMN recorded_at DROP NOT NULL,
            ALTER COLUMN recorded_at DROP DEFAULT, ADD COLUMN IF NOT EXISTS merge_report jsonb
    """)
    if _exists(conn, "permission.scheme_merges"):
        conn.execute("""INSERT INTO permission.scheme_sources(scheme_id,merge_report)
                        SELECT scheme_id, (to_jsonb(m)-'scheme_id') ||
                            jsonb_build_object('merged_at',extract(epoch FROM merged_at))
                        FROM permission.scheme_merges m ON CONFLICT(scheme_id)
                        DO UPDATE SET merge_report=excluded.merge_report""")
        _require_empty(conn, """SELECT scheme_id,(to_jsonb(m)-'scheme_id') ||
                                     jsonb_build_object('merged_at',extract(epoch FROM merged_at))
                                FROM permission.scheme_merges m EXCEPT
                                SELECT scheme_id,merge_report FROM permission.scheme_sources""",
                       "Scheme merge report missing or changed")
        conn.execute("DROP TABLE permission.scheme_merges")
    conn.execute("DROP TABLE IF EXISTS permission.scheme_migrations,permission.scheme_migration_history")
    conn.execute("""CREATE OR REPLACE FUNCTION permission.notify_permission_state()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_notify('tfi_changes',TG_TABLE_SCHEMA || ':permission:*'); RETURN NULL; END $$""")
    conn.execute("""CREATE OR REPLACE TRIGGER permission_state_changed AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
                    ON permission.state FOR EACH STATEMENT EXECUTE FUNCTION permission.notify_permission_state()""")


def _accounts(conn):
    conn.execute("""ALTER TABLE portal_identity.two_factor_users ADD COLUMN IF NOT EXISTS
                    recovery_code_digests text[] NOT NULL DEFAULT '{}'""")
    if _exists(conn, "portal_identity.two_factor_recovery_codes"):
        _require_empty(conn, """SELECT 1 FROM portal_identity.two_factor_recovery_codes c
                            LEFT JOIN portal_identity.two_factor_users u USING(username)
                            WHERE u.username IS NULL LIMIT 1""", "Recovery code has no enrolled user")
        conn.execute("""UPDATE portal_identity.two_factor_users u SET recovery_code_digests=c.digests
                        FROM (SELECT username,array_agg(digest ORDER BY digest) AS digests
                              FROM portal_identity.two_factor_recovery_codes GROUP BY username) c
                        WHERE c.username=u.username""")
        _require_empty(conn, """SELECT username,digest FROM portal_identity.two_factor_recovery_codes
                             EXCEPT ALL SELECT username,unnest(recovery_code_digests) FROM portal_identity.two_factor_users""",
                       "Missing recovery digest")
        conn.execute("DROP TABLE portal_identity.two_factor_recovery_codes")
    if _exists(conn, "portal_identity.directory_users"):
        _require_empty(conn, """SELECT 1 FROM portal_identity.directory_users d JOIN portal_identity.user_accounts a
                                ON lower(d.id)=lower(a.username) LIMIT 1""", "Directory identity collides with an account")
        _require_empty(conn, """SELECT 1 FROM portal_identity.directory_users d JOIN portal_identity.passwords p
                                ON lower(d.id)=lower(p.username) LIMIT 1""", "Directory identity already has credentials")
        conn.execute("""INSERT INTO portal_identity.user_accounts(username,display_name,email,status,session_version,
                             created_at,updated_at,updated_by,category)
                        SELECT id,name,'','disabled',0,now(),now(),'portal','member' FROM portal_identity.directory_users""")
        conn.execute("DROP TABLE portal_identity.directory_users")
    conn.execute("""CREATE OR REPLACE FUNCTION portal_identity.advance_account_revision()
                    RETURNS trigger LANGUAGE plpgsql SET search_path=portal_identity,pg_catalog AS $$
                    BEGIN
                        INSERT INTO account_revision VALUES (true,1) ON CONFLICT(singleton)
                        DO UPDATE SET revision=account_revision.revision+1;
                        PERFORM pg_notify('tfi_changes',TG_TABLE_SCHEMA || ':account:*');
                        RETURN NULL;
                    END $$""")
    conn.execute("""CREATE OR REPLACE TRIGGER password_revision_changed
                    AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON portal_identity.passwords
                    FOR EACH STATEMENT EXECUTE FUNCTION portal_identity.advance_account_revision()""")
    conn.execute("""DELETE FROM portal_identity.access_audit WHERE action='test_browser_session_provisioned'""")
    conn.execute("""DELETE FROM portal_identity.agent_tokens WHERE managed_by='portal_script_run'
                    AND (enabled IS FALSE OR expires_at < transaction_timestamp())""")


def _deleted_users(conn):
    # Run after resource.prepare_deletions and before hard-deleting any user.
    conn.execute("""INSERT INTO resource_registry.deleted_identities
                    (kind,resource_id,title,deleted_by,deleted_at,cause)
                    SELECT 'user',username,display_name,updated_by,updated_at,'delete-user:' || username
                    FROM portal_identity.user_accounts WHERE status='deleted'
                    ON CONFLICT(kind,resource_id) DO NOTHING""")
    _require_empty(conn, """SELECT username FROM portal_identity.user_accounts WHERE status='deleted'
                            EXCEPT SELECT resource_id FROM resource_registry.deleted_identities WHERE kind='user'""",
                   "Deleted user lacks a permanent deletion record")
    for table in ("passwords", "passkey_users", "two_factor_users", "user_access_tokens",
                  "password_reset_tokens", "user_invitations"):
        conn.execute(sql.SQL("""DELETE FROM portal_identity.{} c USING portal_identity.user_accounts u
                             WHERE c.username=u.username AND u.status='deleted'""").format(sql.Identifier(table)))
    conn.execute("DELETE FROM portal_identity.user_accounts WHERE status='deleted'")
    conn.execute("""DELETE FROM portal_identity.agent_tokens t USING resource_registry.deleted_identities d
                    WHERE d.kind='resident' AND t.agent_id=d.resource_id""")


def _lifecycle(conn):
    conn.execute("""ALTER TABLE resource_lifecycle.scopes ADD COLUMN IF NOT EXISTS assigned_residents
                    text[] NOT NULL DEFAULT '{}'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS scopes_assigned_residents ON resource_lifecycle.scopes
                    USING gin(assigned_residents) WHERE state<>'complete'""")
    if _exists(conn, "resource_lifecycle.members"):
        conn.execute("""UPDATE resource_lifecycle.scopes s SET assigned_residents=m.actors
                        FROM (SELECT scope_id,array_agg(actor ORDER BY actor) actors
                              FROM resource_lifecycle.members GROUP BY scope_id) m
                        WHERE s.id=m.scope_id AND s.state<>'complete'""")
        _require_empty(conn, """SELECT m.scope_id,m.actor FROM resource_lifecycle.members m
                               LEFT JOIN resource_lifecycle.scopes s ON s.id=m.scope_id
                               WHERE s.id IS NULL OR (s.state<>'complete' AND NOT m.actor=ANY(s.assigned_residents))""",
                       "TAU assignment was lost")
        conn.execute("DROP TABLE resource_lifecycle.members")
    if _exists(conn, "resource_lifecycle.retired_allocations"):
        _require_empty(conn, """SELECT 1 FROM resource_lifecycle.retired_allocations r
                                JOIN resource_lifecycle.scopes s ON s.id=r.scope_id
                                WHERE s.state<>'complete' LIMIT 1""", "Unfinished retired allocation")
        conn.execute("DROP TABLE resource_lifecycle.retired_allocations")
    if _exists(conn, "resource_lifecycle.allocation_corrections"):
        _require_empty(conn, "SELECT 1 FROM resource_lifecycle.allocation_corrections LIMIT 1",
                       "Nonempty historical allocation corrections require an audit destination")
        conn.execute("DROP TABLE resource_lifecycle.allocation_corrections")


def migrate(conn):
    with conn.cursor(row_factory=tuple_row) as cur:
        transfer = _receipts(cur)
        _schemes(cur)
        _retire_policy(cur)
        _accounts(cur)
        _lifecycle(cur)
        _deleted_users(cur)
        return transfer


def verify(conn):
    with conn.cursor(row_factory=tuple_row) as cur:
        _verify(cur)


def _verify(conn):
    for name in ("resource_lifecycle.members", "resource_lifecycle.retired_allocations",
                 "resource_lifecycle.allocation_corrections", "instruction_receipts.instruction_retry_guards", "permission.active_scheme", "permission.scheme_merges",
                 "permission.scheme_migrations", "permission.scheme_migration_history", "portal_identity.directory_users",
                 "portal_identity.two_factor_recovery_codes", *(s+".instruction_retry_guards" for s in SERVICE_SCHEMAS.values())):
        if _exists(conn, name):
            raise ValueError(f"Retired relation remains: {name}")
    for schema in SERVICE_SCHEMAS.values():
        for suffix in ("executing", "expired"):
            if not _exists(conn, f"{schema}.instruction_executions_{suffix}_idx"):
                raise ValueError(f"Missing {suffix} receipt index in {schema}")
    _require_empty(conn, """SELECT 1 FROM instruction_receipts.instruction_executions
                        WHERE status='expired' AND (caller<>'' OR instruction<>'' OR scope_id<>'' OR
                              request_key !~ '^[0-9a-f]{64}$' OR error_json<>'null'::jsonb OR
                              references_json<>'null'::jsonb OR fingerprint<>'' OR recovery_key<>'') LIMIT 1""",
                   "Expired receipt retains business data or lacks a digest")
    _require_empty(conn, """SELECT 1 FROM portal_identity.user_accounts WHERE status='deleted'""",
                   "Deleted account remains")
    _require_empty(conn, """SELECT 1 FROM portal_identity.agent_tokens t JOIN resource_registry.deleted_identities d
                            ON d.kind='resident' AND d.resource_id=t.agent_id LIMIT 1""",
                   "Deleted Resident retains bearer")
    _require_empty(conn, """SELECT 1 FROM portal_identity.access_audit WHERE action='test_browser_session_provisioned'
                            LIMIT 1""", "Test browser provisioning audit remains")
    for relation, trigger in (("permission.state", "permission_state_changed"),
                              ("portal_identity.user_accounts", "account_revision_changed"),
                              ("portal_identity.passwords", "password_revision_changed")):
        if not conn.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s)
                               AND tgname=%s AND tgenabled IN ('O','A')""", (relation, trigger)).fetchone():
            raise ValueError(f"Missing enabled trigger {relation}.{trigger}")
    for schema in SERVICE_SCHEMAS.values():
        leaf = f"{schema}.instruction_executions"
        if not conn.execute("""SELECT 1 FROM pg_inherits WHERE inhrelid=to_regclass(%s)
                            AND inhparent='instruction_receipts.instruction_executions'::regclass""", (leaf,)).fetchone():
            raise ValueError(f"Detached receipt partition {leaf}")
        if not conn.execute("""SELECT 1 FROM pg_index WHERE indexrelid=to_regclass(%s)
                             AND indrelid=to_regclass(%s) AND indisvalid AND indisunique""",
                            (leaf + "_request_idx", leaf)).fetchone():
            raise ValueError(f"Missing unique request identity index on {leaf}")
