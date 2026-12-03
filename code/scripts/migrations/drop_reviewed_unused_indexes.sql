-- Run offline on the target database. Each tuple names a reviewed ordinary index.
DO $migration$
DECLARE
    target record;
    installed record;
BEGIN
    FOR target IN SELECT * FROM (VALUES
        ('paper', 'reader_translation_verified_results', 'reader_translation_verified_lookup', 'USING btree (lookup_key, published_at DESC, task_id)'),
        ('execution_instructions', 'instruction_executions', 'instruction_executions_scope_idx', 'USING btree (scope_kind, scope_id, updated_at)'),
        ('chatrooms', 'members', 'room_member_idx', 'USING btree (actor, chatroom_id)'),
        ('harness_effectiveness', 'harness_strategy_observations', 'harness_strategy_load_idx', 'USING btree (load_family, production_variant, recorded_at)'),
        ('paper', 'notes', 'notes_created', 'USING btree (created_at, note_id)'),
        ('paper', 'reviews', 'reviews_created', 'USING btree (created_at, review_id)'),
        ('harness_evolution_backup', 'legacy_harness_auto_policy_state', 'legacy_harness_auto_policy_state_updated_at_idx', 'USING btree (updated_at)'),
        ('harness_evolution_backup', 'legacy_harness_strategy_observations', 'legacy_harness_strategy_obser_load_family_production_varian_idx', 'USING btree (load_family, production_variant, recorded_at)'),
        ('harness_evolution_backup', 'legacy_harness_strategy_observations', 'legacy_harness_strategy_obser_scope_provider_load_family_re_idx', 'USING btree (scope, provider, load_family, recorded_at DESC)'),
        ('portal_identity', 'login_attempts', 'login_attempt_expiry_idx', 'USING btree (expires_at)'),
        ('portal_identity', 'password_reset_tokens', 'reset_expiry_idx', 'USING btree (expires_at)'),
        ('portal_identity', 'user_access_tokens', 'access_token_username_idx', 'USING btree (username)'),
        ('portal_identity', 'user_invitations', 'invitation_username_idx', 'USING btree (username)'),
        ('portal_wall', 'wall_jobs', 'wall_job_project_status_idx', 'USING btree (project, status)')
    ) AS reviewed(schema_name, table_name, index_name, definition)
    LOOP
        SELECT t.relname AS table_name, i.indisunique, i.indisreplident, i.indisclustered,
               substring(pg_get_indexdef(idx.oid) FROM 'USING .*$') AS definition
          INTO installed
          FROM pg_catalog.pg_namespace n
          JOIN pg_catalog.pg_class idx ON idx.relnamespace = n.oid
          LEFT JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
          LEFT JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
         WHERE n.nspname = target.schema_name AND idx.relname = target.index_name;
        IF FOUND THEN
            IF installed.table_name IS DISTINCT FROM target.table_name OR installed.indisunique
               OR installed.indisreplident OR installed.indisclustered
               OR installed.definition IS DISTINCT FROM target.definition THEN
                RAISE EXCEPTION 'Unexpected definition of %.%', target.schema_name, target.index_name;
            END IF;
            EXECUTE format('DROP INDEX %I.%I', target.schema_name, target.index_name);
        END IF;
    END LOOP;
END;
$migration$;
