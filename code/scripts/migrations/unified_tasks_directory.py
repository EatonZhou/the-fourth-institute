"""Offline conversion of directory effects, prepared file publications and TAU cancellation."""
from management_common.portal.database import _database_schema
from management_common.directory.cleanup_store import install_cleanup_guard, install_cleanup_indexes
from management_portal.features.test_framework.tau_residents import TAU_ACTOR


def table(schema, name):
    return f'"{_database_schema(schema)}"."{name}"'


def exists(connection, relation):
    return connection.execute("SELECT to_regclass(%s) IS NOT NULL AS present", (relation,)).fetchone()['present']


def _check(connection, query, message, params=None):
    if connection.execute(query, params).fetchone():
        raise ValueError(message)


def migrate(connection):
    tasks = table('business_tasks', 'tasks')
    cleanup = table('directory_lifecycle', 'cleanup')
    intents = table('resource_registry', 'file_change_intents')
    cancellations = table('tau_cleanup', 'input_cancellations')
    counts = {}
    if exists(connection, cleanup):
        # Old rows recorded the object and actor, but not a service identity.
        # Known run owners are attributable. Unattributed legacy filesystem
        # work is adopted by the registered directory owner.
        connection.execute(f"""CREATE TEMP VIEW unified_cleanup_source AS
            SELECT *, CASE WHEN starts_with(owner_id,'testrun_') OR starts_with(operation_id,'report-delete:')
                    THEN 'web' WHEN starts_with(owner_id,'script_run_') OR starts_with(operation_id,'delete-folder:')
                    THEN 'society' ELSE 'resource' END AS component FROM {cleanup}""")
        # Do not overwrite a task or reuse an old cleanup ID in a different service.
        _check(connection, f"""SELECT 1 FROM unified_cleanup_source s JOIN {tasks} t
            ON t.task_id=s.cleanup_id AND starts_with(t.kind,'directory-cleanup.') LIMIT 1""",
            'Directory cleanup task identity already present before cutover')
        counts['directory_cleanup'] = connection.execute(f"""INSERT INTO {tasks}
            (kind,task_id,owner_service,subject,actor,payload,deadline_at,next_attempt_at,state,
             attempts,last_error,created_at,updated_at,ended_at)
            SELECT 'directory-cleanup.' || component,cleanup_id,CASE component
                   WHEN 'web' THEN 'Web' WHEN 'society' THEN 'SocietyService' ELSE 'ResourceService' END,
                   owner_id,actor,jsonb_build_object('operation_id',operation_id,'location',location,
                        'preserved_locations',preserved_locations),
                   coalesce(completed_at,greatest(now(),available_at)+interval '7 days'),available_at,
                   CASE WHEN completed_at IS NULL THEN 'queued' ELSE 'succeeded' END,
                   attempts,last_error,created_at,coalesce(completed_at,greatest(created_at,available_at)),completed_at
            FROM unified_cleanup_source""").rowcount
        reservations = table('directory_lifecycle','path_reservations')
        if exists(connection, reservations):
            # The original allocation owners froze the native identity in
            # their own versioned reservation before enqueueing deletion.
            connection.execute(f"""UPDATE {tasks} t SET payload=t.payload || jsonb_build_object(
                'allocation_identity',substr(r.purpose,strpos(r.purpose,':')+1)::jsonb->'identity')
                FROM {reservations} r,unified_cleanup_source s WHERE t.task_id=s.cleanup_id
                  AND t.kind='directory-cleanup.'||s.component AND s.completed_at IS NULL
                  AND r.operation_id=s.operation_id AND r.location=s.location
                  AND (starts_with(r.purpose,'temporary-directory-v1:') OR
                       starts_with(r.purpose,'application-container-control-v1:'))""")
            _check(connection,f"""SELECT 1 FROM {tasks}
                WHERE starts_with(kind,'directory-cleanup.') AND state='queued' AND
                  actor IN ('temporary-directory','application-container-owner') AND
                  (payload->>'allocation_identity') IS NULL LIMIT 1""",
                'Pending allocation cleanup requires its original reservation identity')
        connection.execute('DROP VIEW unified_cleanup_source')
        connection.execute(f'DROP TABLE {cleanup}')
        connection.execute(f'DROP FUNCTION IF EXISTS "{_database_schema("directory_lifecycle")}".claim_cleanup()')
    install_cleanup_indexes(connection)
    if exists(connection, table('directory_lifecycle', 'path_reservations')):
        install_cleanup_guard(connection)
    if exists(connection, intents):
        kind = 'resource-file-change'
        _check(connection, f"""SELECT 1 FROM {intents} i LEFT JOIN {tasks} t
            ON t.kind=%s AND t.task_id=i.change_id WHERE t.task_id IS NULL
            OR i.change->>'change_id' IS DISTINCT FROM i.change_id
            OR i.change->>'resource_id' IS DISTINCT FROM i.resource_id
            OR nullif(i.change->>'actor','') IS NULL
            OR t.payload NOT IN ('{{}}'::jsonb,jsonb_build_object('change',i.change,'file_identity',i.file_identity))
            LIMIT 1""", 'Unmatched or conflicting prepared file publication', (kind,))
        counts['file_change_intents'] = connection.execute(f"""UPDATE {tasks} t SET subject=i.resource_id,
            actor=i.change->>'actor',payload=jsonb_build_object('change',i.change,'file_identity',i.file_identity),
            created_at=i.admitted_at,
            state=CASE WHEN i.error IS NOT NULL THEN 'failed' ELSE t.state END,
            ended_at=CASE WHEN i.error IS NOT NULL THEN coalesce(t.ended_at,t.updated_at) ELSE t.ended_at END,
            last_error=coalesce(i.error,t.last_error),
            lease_owner=CASE WHEN i.error IS NULL THEN t.lease_owner END,
            lease_until=CASE WHEN i.error IS NULL THEN t.lease_until END
            FROM {intents} i WHERE t.kind=%s AND t.task_id=i.change_id""", (kind,)).rowcount
        for schema in ('resource_registry', 'resource_content_changes'):
            receipts = table(schema, 'content_changes')
            if exists(connection, receipts):
                connection.execute(f"""UPDATE {tasks} t SET subject=r.payload->>'resource_id',actor=r.actor,
                    state='succeeded',ended_at=coalesce(t.ended_at,t.updated_at),lease_owner=NULL,lease_until=NULL,
                    last_error='',result_ref=jsonb_build_object('change_id',r.change_id)
                    FROM {receipts} r WHERE t.kind=%s AND t.task_id=r.change_id""", (kind,))
                break
        _check(connection, f"""SELECT 1 FROM {tasks} t WHERE kind=%s AND state IN ('queued','running','expiring')
            AND NOT (payload ? 'change' AND payload ? 'file_identity') LIMIT 1""",
            'Pending file publication has neither an intent nor a receipt', (kind,))
        connection.execute(f'DROP TABLE {intents}')
    if exists(connection, cancellations):
        kind = 'tau-input-cancellation'
        _check(connection, f"""SELECT 1 FROM {cancellations} c LEFT JOIN {tasks} t
            ON t.task_id=c.message_id AND t.kind=%s WHERE t.task_id IS NULL
            OR c.status NOT IN ('pending','completed','failed') OR t.payload NOT IN
            ('{{}}'::jsonb,jsonb_build_object('resident_id',c.resident_id,'case_id',c.case_id,'run_id',c.run_id))
            LIMIT 1""", 'Unmatched or conflicting TAU cancellation', (kind,))
        counts['tau_cancellations'] = connection.execute(f"""UPDATE {tasks} t SET subject=c.resident_id,actor=%s,
            payload=jsonb_build_object('resident_id',c.resident_id,'case_id',c.case_id,'run_id',c.run_id),
            state=CASE c.status WHEN 'completed' THEN 'succeeded' WHEN 'failed' THEN 'failed' ELSE t.state END,
            ended_at=CASE WHEN c.status='pending' THEN t.ended_at ELSE coalesce(t.ended_at,t.updated_at) END,
            lease_owner=CASE WHEN c.status='pending' THEN t.lease_owner END,
            lease_until=CASE WHEN c.status='pending' THEN t.lease_until END,
            last_error=coalesce(nullif(c.reason,''),t.last_error)
            FROM {cancellations} c WHERE t.kind=%s AND t.task_id=c.message_id""", (TAU_ACTOR, kind)).rowcount
        connection.execute(f'DROP TABLE {cancellations}')
        connection.execute(f'DROP SCHEMA "{_database_schema("tau_cleanup")}" RESTRICT')
    return counts
