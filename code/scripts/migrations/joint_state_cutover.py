"""Apply the state protocol and table consolidation in one caller-owned transaction."""
from psycopg import sql
from psycopg.rows import tuple_row

from . import state_cutover_cache as cache
from . import state_cutover_changes as changes
from . import state_cutover_common as common
from . import state_cutover_creation_intents as creation
from . import state_cutover_distribution as distribution
from . import state_cutover_execution as execution
from . import state_cutover_history as history
from . import state_cutover_identity as identity
from . import state_cutover_native as native
from . import state_cutover_paper as paper
from . import state_cutover_retirement as retirement
from . import state_cutover_provider_validation as validation
from . import state_cutover_resource as resource
from . import state_cutover_society as society
from . import state_cutover_society_tasks as society_tasks


# These facts survive the removal of their former owners. The comparison is on
# original identifiers, so newly added events cannot mask the loss of old ones.
PERMANENT = {
    "society.conversation_states": ("resident_id",),
    "society.conversation_events": ("resident_id", "cursor"),
    "society.conversation_input_states": ("resident_id", "message_id"),
    "society.trigger_paths": ("trigger_path_id",),
    "society.trigger_path_steps": ("step_id",),
    "agent.segments": ("segment_id",),
    "agent.agent_artifacts": ("operation_id",),
    "agent.executions": ("execution_id",),
    "business_tasks.tasks": ("kind", "task_id"),
    "execution_runtime.executions": ("execution_id",),
}


def _history(cursor, *, compare):
    for name, columns in PERMANENT.items():
        original = sql.Identifier(*name.split("."))
        saved = sql.Identifier("joint_original_" + name.replace(".", "_"))
        fields = sql.SQL(", ").join(map(sql.Identifier, columns))
        if compare:
            lost = cursor.execute(sql.SQL("""
                SELECT 1 FROM (SELECT {} FROM pg_temp.{} EXCEPT SELECT {} FROM {}) AS missing
                LIMIT 1
            """).format(fields, saved, fields, original)).fetchone()
            if lost:
                raise RuntimeError(f"Permanent record lost during migration in {name}")
            cursor.execute(sql.SQL("DROP TABLE pg_temp.{}").format(saved))
        else:
            cursor.execute(sql.SQL("CREATE TEMP TABLE {} ON COMMIT DROP AS SELECT {} FROM {}")
                           .format(saved, fields, original))


def _detach_conversations(cursor):
    # Input states and events may still cascade from their permanent header.
    # Remove only the links from headers and question closures to live Residents.
    rows = cursor.execute("""
        SELECT n.nspname, t.relname, k.conname FROM pg_constraint k
          JOIN pg_class t ON t.oid=k.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
         WHERE k.contype='f' AND k.confrelid='society.residents'::regclass
           AND n.nspname='society' AND t.relname IN ('conversation_states','conversation_question_closures')
    """).fetchall()
    for ns, name, constraint in rows:
        cursor.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}")
                       .format(sql.Identifier(ns, name), sql.Identifier(constraint)))


def run(conn):
    if conn.autocommit:
        raise ValueError("Joint cutover requires an outer transaction")
    history.capture(conn)
    with conn.cursor(row_factory=tuple_row) as cur:
        _history(cur, compare=False)
        _detach_conversations(cur)
    # Capture stream watermarks and expand the shared owners before retiring
    # source tables. Install the generated notification triggers on the final schema.
    changes.prepare(conn)
    resource.prepare_deletions(conn)
    native.migrate(conn)
    society.migrate(conn)
    society_tasks.migrate(conn)
    creation.migrate(conn)
    resource.migrate(conn)
    # Install the replacement paper-access triggers before permission edits enqueue deferred checks.
    paper.migrate(conn)
    identity.migrate(conn)
    execution.migrate(conn)
    validation.migrate(conn)
    changes.migrate_sources(conn)
    distribution.migrate(conn)
    retirement.migrate(conn)
    common.migrate(conn)
    cache.migrate(conn)
    with conn.cursor(row_factory=tuple_row) as cur:
        _history(cur, compare=True)
    history.compare(conn)
    verify(conn)


def verify(conn):
    for domain in (native, society, society_tasks, creation, resource, identity, execution, paper, validation, changes, distribution, retirement, common, cache):
        domain.verify(conn)
    with conn.cursor(row_factory=tuple_row) as cur:
        if cur.execute("""
            SELECT 1 FROM pg_constraint WHERE contype='f'
              AND conrelid='society.conversation_states'::regclass
              AND confrelid='society.residents'::regclass
        """).fetchone():
            raise RuntimeError("Permanent conversation history still depends on the lifetime of a Resident")
