-- All four migrations are single atomic DO statements. Include this file in
-- the caller's transaction for an all-or-nothing schema and data cutover.
\set ON_ERROR_STOP on
DO $target$
BEGIN
    IF coalesce(current_setting('portal.migration_namespace', true), '') <> '' THEN
        RAISE EXCEPTION 'Section 5 cutover expects the unprefixed deployment schemas';
    END IF;
END
$target$;
\ir rename_society_schema.sql
\ir plan312_storage_cleanup.sql
\ir workbench_jsonb.sql
\ir drop_reviewed_unused_indexes.sql
