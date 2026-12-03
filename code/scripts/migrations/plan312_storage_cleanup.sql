-- Offline, after the Society schema rename and before starting new services.
\set ON_ERROR_STOP on
DO $migration$
DECLARE
    item record;
    has_data boolean;
BEGIN
    IF to_regnamespace('lineage') IS NOT NULL THEN
        RAISE EXCEPTION 'Run the Society schema rename before storage cleanup';
    END IF;
    FOR item IN SELECT * FROM (VALUES
        ('script_runs','runs','memory_mb'), ('script_runs','runs','network'),
        ('society','resident_recovery','project_bootstrap_json')
    ) AS cols(ns, tbl, col)
    LOOP
        IF EXISTS (SELECT FROM pg_attribute
            WHERE attrelid=to_regclass(format('%I.%I',item.ns,item.tbl))
              AND attname=item.col AND NOT attisdropped) THEN
            EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE',item.ns,item.tbl);
            EXECUTE format('SELECT EXISTS(SELECT FROM %I.%I WHERE %I IS NOT NULL)',
                           item.ns,item.tbl,item.col) INTO has_data;
            IF has_data THEN
                RAISE EXCEPTION 'Unexpected values in %.%.%',item.ns,item.tbl,item.col;
            END IF;
            EXECUTE format('ALTER TABLE %I.%I DROP COLUMN %I',item.ns,item.tbl,item.col);
        END IF;
    END LOOP;
    IF to_regclass('paper.reader_translation_verified_results') IS NOT NULL THEN
        LOCK TABLE paper.reader_translation_verified_results IN ACCESS EXCLUSIVE MODE;
        IF EXISTS (SELECT FROM paper.reader_translation_verified_results) THEN
            RAISE EXCEPTION 'Unexpected translation results; review before dropping';
        END IF;
        DROP TABLE paper.reader_translation_verified_results;
    END IF;
    IF to_regclass('telepus.telegram_inputs') IS NOT NULL THEN
        ALTER TABLE telepus.telegram_inputs RENAME TO inputs;
        ALTER TABLE telepus.inputs RENAME COLUMN telegram_message_id TO platform_message_id;
        IF EXISTS (SELECT FROM pg_constraint WHERE conrelid='telepus.inputs'::regclass
                   AND contype='p' AND conname='telegram_inputs_pkey') THEN
            ALTER TABLE telepus.inputs RENAME CONSTRAINT telegram_inputs_pkey TO inputs_pkey;
        END IF;
        ALTER INDEX IF EXISTS telepus.telegram_inputs_open_idx RENAME TO inputs_open_idx;
    END IF;
    IF to_regclass('portal_wall.wall_unregister_audit') IS NOT NULL AND NOT EXISTS
        (SELECT FROM pg_constraint WHERE conrelid=to_regclass('portal_wall.wall_unregister_audit')
          AND contype='p') THEN
        ALTER TABLE portal_wall.wall_unregister_audit ADD COLUMN audit_id BIGINT
            GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
    END IF;
    DROP TABLE IF EXISTS resident_context.work_summary_legacy_archive,
        resident_context.work_summary_retired, resident_context.work_summary_snapshot_archive;
END
$migration$;
