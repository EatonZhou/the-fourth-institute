-- psql autocommit, while the services are offline, after storage cleanup.
-- Each rewrite is atomic. Repeating a completed rewrite only costs time and space.
\set ON_ERROR_STOP on
SELECT format('VACUUM (FULL, ANALYZE) %I.%I', n.nspname,c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='society' AND c.relkind='r'
   AND c.relname IN ('trigger_path_steps','instruction_retry_guards')
 ORDER BY c.relname
\gexec
