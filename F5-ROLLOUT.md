# F5 Execution account usage cutover

This package owns only `accounts` and `daily_usage` currently addressed through
the `execution_account_usage` schema. It does not touch scheduler
`execution_account_usage_hourly`, observation history, or provider call flow.

## Rollout sequence

1. Publish the compatible `AccountUsageStore` and migration module to every
   Execution instance. No monitor stop is needed. Before activation the routing
   row is absent, so both old binaries and this release use the old schema.
2. Run `python -m management_portal.execution.accounts.usage_partition_migration
   prepare` once under the normal Execution database identity. This installs
   empty LIST parents under the namespace-resolved `execution_accounts` schema,
   adds `service='execution'` plus validated checks to the two old physical
   tables, and builds partition keys with `CREATE UNIQUE INDEX CONCURRENTLY`.
   DML remains directed at the old tables. An interrupted concurrent index is
   removed and rebuilt on retry; duplicates/invalid checks stop preparation.
3. Run `...usage_partition_migration activate`. It sets a bounded lock timeout,
   attaches both existing table OIDs, attaches their prepared unique indexes,
   and publishes the active route row in one transaction. On lock timeout the
   transaction rolls back; retry after the conflicting short transaction ends.
4. Run `...usage_partition_migration readback` and retain its JSON. Require
   `active`, `attached`, `indexes_valid`, and `digest_matches` for both tables.
   The existing monitor keeps its public contract and continues writing the
   old relation address; compatible stores route through the parent. Both
   addresses reach the same physical rows. Explicit dates, missing-date
   preservation, zero corrections and `observed_at` ordering are unchanged.

## Rollback

Run `...usage_partition_migration rollback`. It removes the route row while
holding the row lock used by compatible transactions, detaches the same two
children and drops only the empty parent relations. It does not copy, truncate,
or restore a backup. The `service` column/check and concurrent child indexes
remain harmless on the old relation, including for old INSERT column lists.
If DDL encounters its lock timeout, the transaction is wholly rolled back and
the active route remains intact; retry in the approved change window. Do not
drop child-only indexes/columns or roll back database state from an old dump.

For disaster recovery from a pre-cutover dump, restore into an isolated staging
namespace, install the compatibility code there, compare the original account
and date rows, then run prepare/activate against that staged instance. Do not
restore an old snapshot over a live migrated schema: post-cutover old and new
writers have already committed into the shared physical children. The online
rollback procedure above retains those rows and is the supported layout return.

## Package evidence

`tests/core/execution/test_execution_account_usage_partition_migration.py`
exercises actual old SQL and new store writes before and after attach, concurrent
old/new writers, exact bidirectional row comparison, idempotent retry, lock
timeout rollback and subsequent successful retry, and data-preserving detach.
The existing `test_account_usage_store.py` remains the date and correction
contract. The package performs no production DDL by itself; all DDL is an
explicit command.

## Restore a default distribution archive

The public archive retains the account usage schema definitions present in the
source, including its physical partition attachments and indexes. Live rows
and frozen-history copies from either usage address, and the active route
row, stay on the source. This does not change the rules for unrelated
Execution Account definitions.

1. Materialize and restore the archive with the distribution installer into
   a new PostgreSQL database. Use the new instance's canonical schema names.
   Older archives may have no account usage schema.
2. Run the normal offline Execution storage installer. It creates the two
   compatible legacy relations when missing. Any restored usage relations
   remain empty. Verify the launch uses the target instance's own endpoint.
3. Verify an initial monitor sample at the legacy address, using only
   target-local account data. Legacy writers may start in this phase. A cold
   readback reports inactive even when the archive retained attached DDL.
4. If using the new routing, run prepare then activate on that target.
   Prepare checks/reuses the restored indexes and leaves attached relations
   intact. Activate records the target-local route. Readback compares both
   physical addresses in one repeatable snapshot. Verify both attachments,
   valid indexes and equal digests, then verify the first routed monitor
   sample and a write from an old binary reach the same physical leaf.
5. Use the rollback procedure above if returning to the legacy route.
   Keep the leaf relations and their data throughout.

A public distribution archive is suitable for provisioning a new instance.
For recovery of private historical account usage, use a separately authorized
database backup that actually contains those rows.
