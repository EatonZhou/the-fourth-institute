-- Run with psql -v ON_ERROR_STOP=1 against the stopped installation's database.
-- Package columns hold serialized objects. Response holds verbatim reply text,
-- even when that text happens to look like JSON. Preserve SQL NULL as NULL.
DO $migration$
DECLARE
    target record;
    old_type regtype;
    changes text[];
    col text;
BEGIN
    FOR target IN
        SELECT * FROM (VALUES
            ('page_packages', ARRAY['manifest', 'panels']),
            ('application_packages', ARRAY['application']),
            ('generations', ARRAY['response'])
        ) AS targets(table_name, column_names)
    LOOP
        IF to_regclass(format('workbenches.%I', target.table_name)) IS NULL THEN
            CONTINUE;
        END IF;
        changes := ARRAY[]::text[];
        FOREACH col IN ARRAY target.column_names LOOP
            SELECT atttypid INTO STRICT old_type FROM pg_attribute
            WHERE attrelid = to_regclass(format('workbenches.%I', target.table_name))
              AND attname = col AND NOT attisdropped;
            IF old_type = 'jsonb'::regtype THEN
                CONTINUE;
            ELSIF old_type <> 'text'::regtype THEN
                RAISE EXCEPTION 'Unexpected type % for workbenches.%.%', old_type, target.table_name, col;
            END IF;
            changes := array_append(changes, format('ALTER COLUMN %I TYPE jsonb USING %s', col,
                CASE WHEN col = 'response' THEN 'to_jsonb(response)' ELSE format('%I::jsonb', col) END));
        END LOOP;
        IF cardinality(changes) > 0 THEN
            EXECUTE format('ALTER TABLE workbenches.%I %s', target.table_name, array_to_string(changes, ', '));
        END IF;
    END LOOP;
END
$migration$;
