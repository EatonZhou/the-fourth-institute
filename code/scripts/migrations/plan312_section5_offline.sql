-- psql -X -d <target> -f plan312_section5_offline.sql, with services stopped.
\set ON_ERROR_STOP on
BEGIN;
\ir plan312_section5_ddl.sql
COMMIT;
-- PostgreSQL requires VACUUM FULL outside the DDL transaction.
\ir plan312_rewrite.sql
