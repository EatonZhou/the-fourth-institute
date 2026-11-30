# Harness storage rollout

`install_execution_schema()` installs the canonical `harness_evolution` tables
and applies the two compatibility mirrors before Execution admits work. The
packages are committed independently, so failure in one does not mark the
other complete. Once installed, process restarts check the mirror triggers and
skip the historical copy/locks.

The explicit owner operation is also available for deployment tooling:

```sh
python -m management_portal.execution.harness.storage_rollout status --package all
python -m management_portal.execution.harness.storage_rollout apply --package auto-policy
python -m management_portal.execution.harness.storage_rollout apply --package effectiveness
```

`apply` takes both table locks in stable schema/table order, snapshots the old
physical tables once under `harness_evolution_backup.legacy_*`, merges by the
owner timestamp, and installs statement-level advisory serialization plus
transactional row mirrors. Old and current binaries can continue reading and
writing their own schema; all current consumers read the canonical owner view.
The effectiveness package mirrors both physical tables, retaining the legacy
`harness_observations` view and its quality-label join.

If the new version must be rolled back, deploy the compatible old binary and
run `python -m management_portal.execution.harness.storage_rollout rollback
--package <auto-policy|effectiveness|all>`. The operation locks the paired
tables, merges the latest timestamped rows, copies canonical values to the old
schema, and only then removes the triggers. It does not restore the immutable
first-deployment image over newer state. While rolled back, the old schema is authoritative. The inactive canonical table rejects writes, and a restarted current installer refuses to activate it. A subsequent explicit apply, with both tables locked, copies the complete current legacy key set and values into the inactive table before reinstalling the mirrors. Inspect legacy_authoritative in the status receipt.

The backup is retained for manual
forensics/recovery; it is not an automatic rollback source.

After old writers are retired, removal of compatibility tables/triggers is a
separate cleanup and is intentionally not part of this rolling migration.
