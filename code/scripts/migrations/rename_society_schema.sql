-- Run offline before starting Society. A namespaced installation can SET
-- portal.migration_namespace to its normalized database namespace first.
-- The installer also runs this statement after importing historical seeds.
DO $migration$
DECLARE
    prefix text := coalesce(current_setting('portal.migration_namespace', true), '');
    old_schema text;
    new_schema text;
    old_snapshot text;
    new_snapshot text;
    definition text;
BEGIN
    IF prefix <> '' THEN
        IF prefix !~ '^[a-z0-9_]+$' OR octet_length(prefix) > 55 THEN
            RAISE EXCEPTION 'Invalid normalized Portal database namespace';
        END IF;
        prefix := prefix || '_';
    END IF;
    old_schema := prefix || 'lineage';
    new_schema := prefix || 'society';
    -- Match release_snapshot._view_schema for long physical names.
    old_snapshot := old_schema || '_releasing';
    new_snapshot := new_schema || '_releasing';
    IF octet_length(old_snapshot) > 63 THEN
        old_snapshot := left(old_schema, 46) || '_' || left(encode(sha256(convert_to(old_schema, 'UTF8')), 'hex'), 16);
        new_snapshot := left(new_schema, 46) || '_' || left(encode(sha256(convert_to(new_schema, 'UTF8')), 'hex'), 16);
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('portal:migrate:' || new_schema, 0));
    IF to_regnamespace(old_schema) IS NOT NULL THEN
        EXECUTE format('ALTER SCHEMA %I RENAME TO %I', old_schema, new_schema);
    END IF;
    IF to_regnamespace(old_snapshot) IS NOT NULL THEN
        EXECUTE format('ALTER SCHEMA %I RENAME TO %I', old_snapshot, new_snapshot);
    END IF;
    IF to_regclass(format('%I.operator_work', new_schema)) IS NOT NULL THEN
        EXECUTE format('ALTER TABLE %I.operator_work RENAME TO component_work', new_schema);
    END IF;

    -- PostgreSQL retains the text of these two generated trigger bodies.
    -- One enforces pending Workspace moves, the other removes bindings.
    FOR definition IN
        SELECT pg_get_functiondef(p.oid)
          FROM pg_proc p
         WHERE p.pronamespace = to_regnamespace(new_schema)
           AND p.proname IN ('workspace_binding_move_v3', 'workspace_deleted_bindings')
           AND p.pronargs = 0 AND strpos(p.prosrc, '"' || old_schema || '".') > 0
    LOOP
        EXECUTE replace(definition, '"' || old_schema || '".', '"' || new_schema || '".');
    END LOOP;
END
$migration$;
