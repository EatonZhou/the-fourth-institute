-- Run in the templates schema within its upgrade transaction. Published
-- historical snapshots retain their contents and hashes.
UPDATE templates t SET
    body = (body - ARRAY['auto_migrate','auto_migrate_priority']) #- '{tasks,quota}' #- '{tasks,progress}',
    parameters = COALESCE((SELECT jsonb_agg(p ORDER BY i)
        FROM jsonb_array_elements(t.parameters) WITH ORDINALITY AS specs(p,i)
        WHERE p->>'name' NOT IN ('auto_migrate','auto_migrate_priority')), '[]'),
    version = version + 1, updated_at = CURRENT_TIMESTAMP
WHERE kind = 'familize' AND (body ?| ARRAY['auto_migrate','auto_migrate_priority']
    OR body->'tasks' ?| ARRAY['quota','progress']
    OR EXISTS (SELECT 1 FROM jsonb_array_elements(t.parameters) p
               WHERE p->>'name' IN ('auto_migrate','auto_migrate_priority')));

WITH retired AS (
    SELECT 'template_' || substr(encode(sha256(convert_to('builtin-template:family_duty_quota','UTF8')), 'hex'),1,12) AS id
)
UPDATE templates t SET body = jsonb_set(t.body #- ARRAY['duty_snapshots',r.id], '{duties}', (t.body->'duties') - r.id),
    version = version + 1, updated_at = CURRENT_TIMESTAMP
FROM retired r WHERE kind='role' AND t.body->'duties' ? r.id;
DELETE FROM templates WHERE builtin_key='family_duty_quota';
DELETE FROM builtin_template_sources WHERE builtin_key='family_duty_quota';
DELETE FROM installed_builtins WHERE builtin_key='family_duty_quota';
